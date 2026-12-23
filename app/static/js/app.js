/* Midio v2 Frontend Controller – 100 % lokal Vanilla ES6+, SSE, MediaSession, null innerHTML, strengt CSRF-vern */

(() => {
  "use strict";

  const metaCsrf = document.querySelector('meta[name="csrf-token"]');
  let csrfToken = metaCsrf ? metaCsrf.getAttribute("content") || "" : "";
  let isAdmin = document.body.dataset.isAdmin === "1";
  const isDev = document.body.dataset.isDev === "1";
  let defaultPinWarning = document.body.dataset.defaultPin === "1";

  let currentVolume = 55;
  let currentMuted = false;
  let activeCategory = "all";
  let activeMainView = "listen";
  let lastUsbCdStateCache = null;
  let lastGlowArtKey = "";
  let currentPlayingSlug = "";
  let currentOpenPodcastFeedId = 0;
  let currentOpenPodcastTitle = "";
  let browserAudioMode = "off"; // off | only | both
  let activeBrowserStreamKey = "";
  let lastKnownStatus = null;
  let lastHomeServerStatus = null;
  let consecutiveStatusFailures = 0;
  let initialOfflineAutoSwitched = false;
  let didInitialOfflineSync = false;
  let volumeDebounce = null;
  let librarySearchDebounce = null;
  let speakerSliderBusyUntil = 0;
  let lastSpeakersSignature = "";
  let lastPresetsSignature = "";
  let latestSpeakersCache = [];
  let latestPresetsCache = [];
  let latestMultiroomActive = false;
  const pendingSpeakerOps = new Map(); // speakerId -> "connecting" | "disconnecting"
  let pendingRoomPresetId = null; // null | 0 ("Kun Pi") | preset.id
  let multiroomBannerTimer = null;
  let browserAudioBuffering = false;
  let pendingAudioSinkId = "";
  let upgradePollTimer = null;
  let upgradeWasRunning = false;
  let tlsPollTimer = null;
  let tlsWasRunning = false;
  let latestTlsProviders = [];
  let latestTlsConfig = null;
  let toastTimer = null;
  let sseSource = null;
  let sseHealthy = false;
  let screencastStream = null;
  let screencastRecorder = null;
  let screencastPeer = null;
  let screencastActive = false;
  let screencastFrozen = false;
  let screencastSessionToken = "";
  let screencastDisconnectGrace = null;
  let activeRadioCountry = (document.body.dataset.radioCountry || "NO").toUpperCase();
  let pendingCountrySwitch = "";
  let pendingConferencePayload = null;
  let pendingHotspotPayload = null;
  let latestConferencePin = "";
  let latestConferenceRequirePin = false;
  let lastQrSignature = "";
  let lastHotspotQrSig = "";
  let openAdminToCountryTab = false;
  let pendingAdminTabAfterLogin = "";
  let pendingAdminFocusSelector = "";
  let fsSeekDragging = false;
  let fsKioskActive = false;
  let fsWakeLock = null;

  const COUNTRY_LABELS = {
    NO: { nb: "Norge", en: "Norway", curated: true },
    GB: { nb: "Storbritannia (UK)", en: "United Kingdom", curated: true },
    US: { nb: "USA", en: "United States", curated: true },
    AU: { nb: "Australia", en: "Australia", curated: true },
    CA: { nb: "Canada", en: "Canada", curated: true },
    SE: { nb: "Sverige", en: "Sweden", curated: false },
    DK: { nb: "Danmark", en: "Denmark", curated: false },
    FI: { nb: "Finland", en: "Finland", curated: false },
    IS: { nb: "Island", en: "Iceland", curated: false },
    IE: { nb: "Irland", en: "Ireland", curated: false },
    NZ: { nb: "New Zealand", en: "New Zealand", curated: false },
    DE: { nb: "Tyskland", en: "Germany", curated: false },
    NL: { nb: "Nederland", en: "Netherlands", curated: false },
    BE: { nb: "Belgia", en: "Belgium", curated: false },
    FR: { nb: "Frankrike", en: "France", curated: false },
    ES: { nb: "Spania", en: "Spain", curated: false },
    IT: { nb: "Italia", en: "Italy", curated: false },
    PT: { nb: "Portugal", en: "Portugal", curated: false },
    CH: { nb: "Sveits", en: "Switzerland", curated: false },
    AT: { nb: "Østerrike", en: "Austria", curated: false },
    PL: { nb: "Polen", en: "Poland", curated: false },
    CZ: { nb: "Tsjekkia", en: "Czechia", curated: false },
    JP: { nb: "Japan", en: "Japan", curated: false },
    BR: { nb: "Brasil", en: "Brazil", curated: false },
    ZA: { nb: "Sør-Afrika", en: "South Africa", curated: false },
  };

  function getCountryLabel(code) {
    const c = String(code || "NO").toUpperCase();
    const entry = COUNTRY_LABELS[c];
    if (!entry) return c;
    return window.MidioI18n && window.MidioI18n.isEn() ? entry.en : entry.nb;
  }

  function detectBrowserCountry() {
    // 1. Tidssone er mest pålitelig for fysisk land (mange i Europa/Australia bruker en-US som OS-språk)
    let tzCountry = "";
    try {
      const tz = String(Intl.DateTimeFormat().resolvedOptions().timeZone || "");
      if (tz === "Europe/Oslo" || tz === "Arctic/Longyearbyen") tzCountry = "NO";
      else if (["Europe/London", "Europe/Belfast", "Europe/Jersey", "Europe/Guernsey", "Europe/Isle_of_Man"].includes(tz)) tzCountry = "GB";
      else if (tz === "Europe/Dublin") tzCountry = "IE";
      else if (tz.startsWith("Australia/")) tzCountry = "AU";
      else if (tz === "Pacific/Auckland" || tz === "Pacific/Chatham") tzCountry = "NZ";
      else if (
        [
          "America/Toronto",
          "America/Vancouver",
          "America/Montreal",
          "America/Halifax",
          "America/Edmonton",
          "America/Winnipeg",
          "America/St_Johns",
          "America/Regina",
        ].includes(tz)
      ) {
        tzCountry = "CA";
      } else if (
        [
          "America/New_York",
          "America/Chicago",
          "America/Denver",
          "America/Los_Angeles",
          "America/Phoenix",
          "America/Anchorage",
          "Pacific/Honolulu",
          "America/Detroit",
          "America/Boise",
        ].includes(tz) ||
        tz.startsWith("America/Indiana/") ||
        tz.startsWith("America/Kentucky/")
      ) {
        tzCountry = "US";
      } else if (tz === "Europe/Stockholm") tzCountry = "SE";
      else if (tz === "Europe/Copenhagen") tzCountry = "DK";
      else if (tz === "Europe/Helsinki") tzCountry = "FI";
      else if (tz === "Atlantic/Reykjavik") tzCountry = "IS";
      else if (tz === "Europe/Berlin") tzCountry = "DE";
      else if (tz === "Europe/Amsterdam") tzCountry = "NL";
      else if (tz === "Europe/Brussels") tzCountry = "BE";
      else if (tz === "Europe/Paris") tzCountry = "FR";
      else if (tz === "Europe/Madrid") tzCountry = "ES";
      else if (tz === "Europe/Rome") tzCountry = "IT";
      else if (tz === "Europe/Lisbon") tzCountry = "PT";
      else if (tz === "Europe/Zurich") tzCountry = "CH";
      else if (tz === "Europe/Vienna") tzCountry = "AT";
      else if (tz === "Europe/Warsaw") tzCountry = "PL";
      else if (tz === "Europe/Prague") tzCountry = "CZ";
      else if (tz === "Asia/Tokyo") tzCountry = "JP";
      else if (tz === "America/Sao_Paulo") tzCountry = "BR";
      else if (tz === "Africa/Johannesburg") tzCountry = "ZA";
    } catch (_e) {
      // Ignorer
    }

    // 2. Sjekk eksplisitt regionskode i navigator.languages (f.eks. en-GB, en-AU, en-CA, nb-NO)
    let localeCountry = "";
    const langs = Array.isArray(navigator.languages) && navigator.languages.length ? navigator.languages : [navigator.language || ""];
    for (const raw of langs) {
      const parts = String(raw || "").replace("_", "-").split("-");
      if (parts.length >= 2 && parts[1].length === 2) {
        const sub = parts[1].toUpperCase() === "UK" ? "GB" : parts[1].toUpperCase();
        if (COUNTRY_LABELS[sub]) {
          localeCountry = sub;
          break;
        }
      }
    }

    // Hvis tidssone peker på et bestemt land (f.eks. Europe/Oslo eller Europe/London), prioriter det over generisk en-US
    if (tzCountry) {
      if (localeCountry && localeCountry !== "US" && localeCountry !== tzCountry) {
        return tzCountry;
      }
      return tzCountry;
    }
    return localeCountry;
  }

  function tx(nbText, enText) {
    return window.MidioI18n && window.MidioI18n.isEn() ? enText : nbText;
  }

  function tr(key) {
    return window.MidioI18n && window.MidioI18n.t ? window.MidioI18n.t(key) : String(key || "");
  }

  function trB(rawText) {
    return window.MidioI18n ? window.MidioI18n.trBackend(rawText) : String(rawText || "");
  }

  function getSourceLabel(src) {
    const map = window.MidioI18n && window.MidioI18n.isEn()
      ? {
          idle: "Ready",
          radio: "Live Radio",
          podcast: "Podcast",
          audiobook: "Audiobook",
          library: "Local Library",
          video: "HDMI Video",
          screencast: "Screen Share",
          miracast: "Miracast / MICE",
          airplay: "AirPlay 2",
          spotify: "Spotify Connect",
          bluetooth: "Bluetooth",
          line_in: "Turntable • Line-In",
          cd: "USB CD Player",
          dab_fm: "DAB+ / FM Offline",
          nas: "NAS Hi-Fi FLAC",
          calibration: "TrueRoom Calibration",
          alarm: "Alarm Clock",
        }
      : {
          idle: "Klar",
          radio: "Nettradio",
          podcast: "Podkast",
          audiobook: "Lydbok",
          library: "Lokalt Bibliotek",
          video: "HDMI Video",
          screencast: "Skjermdeling",
          miracast: "Miracast / MICE",
          airplay: "AirPlay 2",
          spotify: "Spotify Connect",
          bluetooth: "Bluetooth",
          line_in: "Platespiller • Line-In",
          cd: "USB CD-Spiller",
          dab_fm: "DAB+ / FM Offline",
          nas: "NAS Hi-Fi FLAC",
          calibration: "TrueRoom Kalibrering",
          alarm: "Vekkerklokke",
        };
    return map[src] || src;
  }

  function getDspLabel(prof) {
    const map = window.MidioI18n && window.MidioI18n.isEn()
      ? { flat: "Direct", warm: "Warm", voice: "Voice", night: "Night", bass: "Bass", custom: "Custom" }
      : { flat: "Direkte", warm: "Varm", voice: "Tale", night: "Nattmodus", bass: "Fylde", custom: "Tilpasset" };
    return map[prof] || prof;
  }

  function getDayNames() {
    return window.MidioI18n && window.MidioI18n.isEn()
      ? [[1, "Mo"], [2, "Tu"], [4, "We"], [8, "Th"], [16, "Fr"], [32, "Sa"], [64, "Su"]]
      : [[1, "Ma"], [2, "Ti"], [4, "On"], [8, "To"], [16, "Fr"], [32, "Lø"], [64, "Sø"]];
  }

  function el(tag, className = "", text = "") {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== "") node.textContent = text;
    return node;
  }

  function clearChildren(node) {
    while (node && node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  function createSpinnerSvg(className = "h-4 w-4 shrink-0 animate-spin text-amber-300") {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("fill", "none");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("class", className);

    const circle = document.createElementNS(ns, "circle");
    circle.setAttribute("cx", "12");
    circle.setAttribute("cy", "12");
    circle.setAttribute("r", "9");
    circle.setAttribute("stroke", "currentColor");
    circle.setAttribute("stroke-opacity", "0.25");
    circle.setAttribute("stroke-width", "3");

    const arc = document.createElementNS(ns, "path");
    arc.setAttribute("d", "M21 12a9 9 0 0 0-9-9");
    arc.setAttribute("stroke", "currentColor");
    arc.setAttribute("stroke-width", "3");
    arc.setAttribute("stroke-linecap", "round");

    svg.appendChild(circle);
    svg.appendChild(arc);
    return svg;
  }

  function createSpeakerIconSvg(active = false, cls = "h-4 w-4") {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "2.1");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("class", cls);
    const cone = document.createElementNS("http://www.w3.org/2000/svg", "path");
    cone.setAttribute("stroke-linecap", "round");
    cone.setAttribute("stroke-linejoin", "round");
    cone.setAttribute("d", "M11 5L6 9H3v6h3l5 4V5z");
    svg.appendChild(cone);
    if (active) {
      const wave = document.createElementNS("http://www.w3.org/2000/svg", "path");
      wave.setAttribute("stroke-linecap", "round");
      wave.setAttribute("stroke-linejoin", "round");
      wave.setAttribute("d", "M15.54 8.46a5 5 0 0 1 0 7.07M18.8 5.6a9.5 9.5 0 0 1 0 12.8");
      svg.appendChild(wave);
    }
    return svg;
  }

  function showToast(message, isError = false, isWorking = false) {
    const banner = document.getElementById("toast-banner");
    if (!banner) return;
    const localized = trB(message);
    clearChildren(banner);
    if (isWorking) {
      const row = el("span", "inline-flex items-center gap-2.5");
      row.appendChild(createSpinnerSvg("h-4 w-4 shrink-0 animate-spin text-amber-300"));
      row.appendChild(el("span", "", localized));
      banner.appendChild(row);
      banner.className =
        "pointer-events-none fixed left-1/2 z-[75] w-max max-w-[calc(100vw-2rem)] -translate-x-1/2 rounded-full border border-amber-400/60 bg-zinc-900/95 px-4 py-2.5 text-center text-xs font-semibold text-amber-100 shadow-2xl backdrop-blur-xl sm:text-sm";
      if (toastTimer) {
        clearTimeout(toastTimer);
        toastTimer = null;
      }
      return;
    }

    banner.textContent = localized;
    banner.className = isError
      ? "pointer-events-none fixed left-1/2 z-[75] w-max max-w-[calc(100vw-2rem)] -translate-x-1/2 rounded-full border border-rose-500/50 bg-zinc-900/95 px-4 py-2.5 text-center text-xs font-semibold text-rose-200 shadow-2xl backdrop-blur-xl sm:text-sm"
      : "pointer-events-none fixed left-1/2 z-[75] w-max max-w-[calc(100vw-2rem)] -translate-x-1/2 rounded-full border border-emerald-400/45 bg-zinc-900/95 px-4 py-2.5 text-center text-xs font-semibold text-zinc-50 shadow-2xl backdrop-blur-xl sm:text-sm";
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      banner.classList.add("hidden");
    }, 3200);
  }

  function showProgressToast(message) {
    showToast(message, false, true);
  }

  function setMultiroomProgress(mode, titleText = "", subText = "") {
    const box = document.getElementById("multiroom-progress-banner");
    const spin = document.getElementById("multiroom-progress-spinner");
    const check = document.getElementById("multiroom-progress-check");
    const txt = document.getElementById("multiroom-progress-text");
    const sub = document.getElementById("multiroom-progress-sub");
    const barWrap = document.getElementById("multiroom-progress-bar-wrap");
    if (!box) return;

    if (multiroomBannerTimer) {
      clearTimeout(multiroomBannerTimer);
      multiroomBannerTimer = null;
    }

    if (mode === "hidden") {
      box.classList.add("hidden");
      return;
    }

    box.classList.remove("hidden");
    if (txt) txt.textContent = titleText;
    if (sub) {
      sub.textContent = subText;
      sub.classList.toggle("hidden", !subText);
    }

    if (mode === "working") {
      box.className = "mt-3 rounded-xl border border-amber-400/55 bg-amber-500/12 px-3 py-2.5 shadow-[0_0_20px_rgba(245,158,11,0.12)]";
      if (txt) txt.className = "truncate text-xs font-extrabold text-amber-200";
      spin?.classList.remove("hidden");
      check?.classList.add("hidden");
      barWrap?.classList.remove("hidden");
    } else if (mode === "done") {
      box.className = "mt-3 rounded-xl border border-emerald-400/50 bg-emerald-500/12 px-3 py-2.5";
      if (txt) txt.className = "truncate text-xs font-extrabold text-emerald-200";
      spin?.classList.add("hidden");
      check?.classList.remove("hidden");
      barWrap?.classList.add("hidden");
      multiroomBannerTimer = setTimeout(() => {
        if (pendingSpeakerOps.size === 0 && pendingRoomPresetId === null) {
          box.classList.add("hidden");
        }
      }, 2000);
    }
  }

  // --- Felles lasteindikator & dobbeltrykk-vern for oppstart av lydbok, radio, CD, bibliotek m.m. ---
  let lastPlaybackTriggerEl = null;
  let lastPlaybackTriggerAt = 0;
  let playbackLoadingSeq = 0;
  let playbackLoadingHideTimer = null;
  const inFlightPlaybackPromises = new Map();
  const activeBusyElements = new Set();

  document.addEventListener(
    "pointerdown",
    (ev) => {
      const t =
        ev.target instanceof Element
          ? ev.target.closest("button, [role='button'], [data-action='play-station'], .station-card, .spatial-source-card, .cursor-pointer")
          : null;
      if (t) {
        lastPlaybackTriggerEl = t;
        lastPlaybackTriggerAt = Date.now();
      }
    },
    { capture: true, passive: true }
  );

  document.addEventListener(
    "keydown",
    (ev) => {
      if ((ev.key === "Enter" || ev.key === " ") && ev.target instanceof Element) {
        const t = ev.target.closest("button, [role='button'], [data-action='play-station'], .station-card, .spatial-source-card, .cursor-pointer");
        if (t) {
          lastPlaybackTriggerEl = t;
          lastPlaybackTriggerAt = Date.now();
        }
      }
    },
    { capture: true }
  );

  function isPlaybackStartingNow() {
    return inFlightPlaybackPromises.size > 0;
  }

  function syncDynamicIslandLoadingSpinner(loading) {
    const spin = document.getElementById("pill-loading-spinner");
    const playIcon = document.getElementById("pill-play-icon");
    const stopIcon = document.getElementById("pill-stop-icon");
    const pillBtn = document.getElementById("btn-stop-playback");
    if (!spin) return;
    if (loading) {
      spin.classList.remove("hidden");
      playIcon?.classList.add("hidden");
      stopIcon?.classList.add("hidden");
    } else {
      spin.classList.add("hidden");
      const isPlaying = pillBtn?.dataset.playing === "1";
      playIcon?.classList.toggle("hidden", isPlaying);
      stopIcon?.classList.toggle("hidden", !isPlaying);
    }
  }

  function clearElementPlaybackBusy() {
    document.querySelectorAll(".midio-loader-node").forEach((n) => n.remove());
    activeBusyElements.forEach((elNode) => {
      elNode.classList.remove("midio-play-busy", "midio-stop-busy", "midio-play-busy-rel", "midio-play-busy-compact");
      elNode.removeAttribute("data-midio-loading");
    });
    activeBusyElements.clear();
  }

  function markTriggerElementBusy(rawEl, kind = "start") {
    if (!rawEl || !(rawEl instanceof Element) || !rawEl.isConnected) return;
    clearElementPlaybackBusy();

    const isStop = kind === "stop";
    const busyRingCls = isStop ? "midio-stop-busy" : "midio-play-busy";
    const accentSpinCls = isStop ? "text-rose-300" : "text-amber-300";
    const rect = rawEl.getBoundingClientRect();
    const hasImg = Boolean(rawEl.querySelector("img"));
    const txtLen = (rawEl.textContent || "").trim().length;

    // 1. Små og sirkulære ikonknapper (f.eks. Stopp i topplinje, Nordic/Bento runde knapper, ▶ på CD/NAS, ⟲ NRK)
    if (!hasImg && rect.width > 0 && (rect.width <= 56 || (rect.width <= 68 && txtLen <= 2))) {
      const needRel = window.getComputedStyle(rawEl).position === "static";
      rawEl.classList.add(busyRingCls);
      if (needRel) rawEl.classList.add("midio-play-busy-rel");
      rawEl.setAttribute("data-midio-loading", "1");
      const overlay = el("span", "midio-loader-node midio-loader-overlay");
      const szCls = rect.width >= 46 ? "h-5 w-5" : "h-3.5 w-3.5";
      overlay.appendChild(createSpinnerSvg(`midio-loader-svg ${szCls} animate-spin ${accentSpinCls}`));
      rawEl.appendChild(overlay);
      activeBusyElements.add(rawEl);
      return;
    }

    // 2. Kort / fliser (f.eks. radiokanaler, favorittfliser, Spatial CD-kort, albumkort)
    const cardHost =
      rawEl.matches(".station-card, .spatial-source-card, [data-theme-source]")
        ? rawEl
        : rawEl.closest(".station-card, .spatial-source-card") || (hasImg ? rawEl.closest(".glass-card, .glass-inset") || rawEl : null);
    if (cardHost) {
      const needRel = window.getComputedStyle(cardHost).position === "static";
      cardHost.classList.add(busyRingCls);
      if (needRel) cardHost.classList.add("midio-play-busy-rel");
      cardHost.setAttribute("data-midio-loading", "1");
      const badge = el(
        "span",
        `midio-loader-node pointer-events-none absolute right-2.5 top-2.5 z-10 inline-flex h-6 w-6 items-center justify-center rounded-full border ${
          isStop ? "border-rose-400/55" : "border-amber-400/55"
        } bg-zinc-950/90 shadow-lg`
      );
      badge.appendChild(createSpinnerSvg(`midio-loader-svg h-3.5 w-3.5 animate-spin ${accentSpinCls}`));
      cardHost.appendChild(badge);
      activeBusyElements.add(cardHost);
      return;
    }

    // 3. Vanlige handlingsknapper og sporrader (f.eks. «STOPP» i fullskjerm, «Stopp» på forsiden, «▶ Spill», kapittelrad)
    const isLightBgBtn = /\btext-zinc-950\b/.test(rawEl.className || "");
    const spinCls = isLightBgBtn
      ? "midio-loader-svg h-3.5 w-3.5 shrink-0 animate-spin text-zinc-950"
      : `midio-loader-svg h-3.5 w-3.5 shrink-0 animate-spin ${accentSpinCls}`;
    rawEl.classList.add(busyRingCls, "midio-play-busy-compact");
    rawEl.setAttribute("data-midio-loading", "1");
    const inlineWrap = el("span", "midio-loader-node mr-1.5 inline-flex shrink-0 items-center");
    inlineWrap.appendChild(createSpinnerSvg(spinCls));
    rawEl.prepend(inlineWrap);
    activeBusyElements.add(rawEl);
  }

  function showPlaybackLoadingUi(labelText, kind = "start") {
    if (playbackLoadingHideTimer) {
      clearTimeout(playbackLoadingHideTimer);
      playbackLoadingHideTimer = null;
    }
    const isStop = kind === "stop";
    const pill = document.getElementById("playback-loading-pill");
    const lbl = document.getElementById("playback-loading-label");
    if (lbl) lbl.textContent = labelText || (isStop ? tx("Stopper...", "Stopping...") : tx("Starter...", "Starting..."));
    if (pill) {
      pill.classList.remove("hidden");
      pill.classList.add("inline-flex");
      pill.classList.toggle("border-rose-400/55", isStop);
      pill.classList.toggle("text-rose-100", isStop);
      pill.classList.toggle("border-amber-400/50", !isStop);
      pill.classList.toggle("text-amber-100", !isStop);
      const pillSvg = pill.querySelector("svg");
      if (pillSvg) {
        pillSvg.classList.toggle("text-rose-400", isStop);
        pillSvg.classList.toggle("text-amber-400", !isStop);
      }
    }
    syncDynamicIslandLoadingSpinner(true);
    const freshTrigger = Date.now() - lastPlaybackTriggerAt < 2500 ? lastPlaybackTriggerEl : null;
    if (freshTrigger) {
      markTriggerElementBusy(freshTrigger, kind);
    }
  }

  function hidePlaybackLoadingUi(immediate = false) {
    if (inFlightPlaybackPromises.size > 0 && !immediate) return;
    const finishHide = () => {
      playbackLoadingHideTimer = null;
      if (inFlightPlaybackPromises.size > 0) return;
      const pill = document.getElementById("playback-loading-pill");
      if (pill) {
        pill.classList.add("hidden");
        pill.classList.remove("inline-flex");
      }
      syncDynamicIslandLoadingSpinner(false);
      clearElementPlaybackBusy();
    };
    if (immediate) {
      if (playbackLoadingHideTimer) clearTimeout(playbackLoadingHideTimer);
      finishHide();
    } else {
      if (playbackLoadingHideTimer) clearTimeout(playbackLoadingHideTimer);
      playbackLoadingHideTimer = setTimeout(finishHide, 180);
    }
  }

  function getPlaybackActionMeta(url, method, payload) {
    if (method !== "POST" || typeof url !== "string") return null;
    const pathOnly = url.split("?")[0];
    // Start-handlinger
    if (pathOnly === "/api/player/play") return { label: tx("Starter radio...", "Starting radio..."), kind: "start" };
    if (pathOnly === "/api/player/nrk/restart") return { label: tx("Starter forfra...", "Restarting program..."), kind: "start" };
    if (pathOnly === "/api/player/audiobooks/play") return { label: tx("Starter lydbok...", "Starting audiobook..."), kind: "start" };
    if (pathOnly === "/api/player/audiobooks/chapter") return { label: tx("Bytter kapittel...", "Changing chapter..."), kind: "start" };
    if (pathOnly === "/api/player/cd/play") {
      return {
        label:
          payload && Number(payload.track_num) > 0
            ? tx(`Starter CD-spor ${payload.track_num}...`, `Starting CD track ${payload.track_num}...`)
            : tx("Starter CD...", "Starting CD..."),
        kind: "start",
      };
    }
    if (pathOnly === "/api/player/library/play") return { label: tx("Starter låt...", "Starting track..."), kind: "start" };
    if (pathOnly === "/api/player/nas/play") return { label: tx("Starter fra NAS...", "Starting from NAS..."), kind: "start" };
    if (pathOnly === "/api/player/podcasts/play") return { label: tx("Starter podkast...", "Starting podcast..."), kind: "start" };
    if (pathOnly === "/api/player/linein/start" || pathOnly === "/api/player/vinyl-studio/start") {
      return { label: tx("Starter platespiller...", "Starting turntable..."), kind: "start" };
    }
    if (pathOnly === "/api/player/rtlsdr/fm" || pathOnly === "/api/player/rtlsdr/dab") {
      return { label: tx("Starter DAB+ / FM...", "Starting DAB+ / FM..."), kind: "start" };
    }
    if (pathOnly === "/api/player/queue/next") return { label: tx("Neste spor...", "Next track..."), kind: "start" };
    if (pathOnly === "/api/player/tv/play-local" || pathOnly === "/api/player/tv/play-url") {
      return { label: tx("Starter video...", "Starting video..."), kind: "start" };
    }
    // Stopp- og pause-handlinger
    if (pathOnly === "/api/player/stop") return { label: tx("Stopper...", "Stopping..."), kind: "stop" };
    if (pathOnly === "/api/player/vinyl-studio/stop") {
      return { label: tx("Lagrer og stopper...", "Saving and stopping..."), kind: "stop" };
    }
    if (pathOnly === "/api/player/tv/screencast/stop") {
      return { label: tx("Stopper skjermdeling...", "Stopping screen share..."), kind: "stop" };
    }
    if (pathOnly === "/api/player/tv/control") {
      if (payload?.action === "stop") return { label: tx("Stopper...", "Stopping..."), kind: "stop" };
      if (payload?.action === "toggle_pause") return { label: tx("Pauser / fortsetter...", "Toggling pause..."), kind: "stop" };
    }
    if (pathOnly === "/api/player/fleet/action" && payload?.action === "stop") {
      return { label: tx("Stopper...", "Stopping..."), kind: "stop" };
    }
    if (pathOnly === "/api/player/atmosphere/soundscape" && payload?.mode) {
      return payload.mode === "off"
        ? { label: tx("Stopper lydlandskap...", "Stopping soundscape..."), kind: "stop" }
        : { label: tx("Starter lydlandskap...", "Starting soundscape..."), kind: "start" };
    }
    if (pathOnly === "/api/player/cd/cancel-rip" || pathOnly === "/api/player/audiobooks/cd-rip/cancel") {
      return { label: tx("Avbryter...", "Cancelling..."), kind: "stop" };
    }
    if (pathOnly === "/api/player/cd/eject") {
      return { label: tx("Løser ut CD...", "Ejecting CD..."), kind: "stop" };
    }
    return null;
  }

  async function runWithPlaybackLoading(labelText, dedupKey, asyncFn, kind = "start") {
    if (dedupKey && inFlightPlaybackPromises.has(dedupKey)) {
      return inFlightPlaybackPromises.get(dedupKey);
    }
    const seq = (playbackLoadingSeq += 1);
    const startedAt = Date.now();
    showPlaybackLoadingUi(labelText, kind);

    const taskPromise = (async () => {
      try {
        const res = await asyncFn();
        const elapsed = Date.now() - startedAt;
        if (elapsed < 280) {
          await new Promise((r) => setTimeout(r, 280 - elapsed));
        }
        return res;
      } catch (err) {
        if (seq === playbackLoadingSeq) {
          hidePlaybackLoadingUi(true);
        }
        throw err;
      } finally {
        if (dedupKey) inFlightPlaybackPromises.delete(dedupKey);
        if (seq === playbackLoadingSeq || inFlightPlaybackPromises.size === 0) {
          hidePlaybackLoadingUi(false);
        }
      }
    })();

    if (dedupKey) {
      inFlightPlaybackPromises.set(dedupKey, taskPromise);
    }
    return taskPromise;
  }

  async function apiRequest(url, method = "GET", payload = null) {
    const actionMeta = getPlaybackActionMeta(url, method, payload);
    if (actionMeta) {
      let keySuffix = "";
      try {
        keySuffix = payload ? JSON.stringify(payload) : "";
      } catch (_e) {}
      return runWithPlaybackLoading(
        actionMeta.label,
        `${method}:${url}:${keySuffix}`,
        () => apiRequestCore(url, method, payload),
        actionMeta.kind
      );
    }
    return apiRequestCore(url, method, payload);
  }

  async function apiRequestCore(url, method = "GET", payload = null) {
    const opts = {
      method,
      cache: "no-store",
      headers: {
        Accept: "application/json",
      },
      credentials: "same-origin",
    };
    if (method !== "GET") {
      opts.headers["X-CSRF-Token"] = csrfToken;
      if (payload !== null) {
        opts.headers["Content-Type"] = "application/json";
        opts.body = JSON.stringify(payload);
      }
    }
    const resp = await fetch(url, opts);
    const data = await resp.json().catch(() => ({ ok: false, error: tx("Ugyldig svar fra server.", "Invalid response from server.") }));
    if (data && typeof data.csrf_token === "string" && data.csrf_token) {
      csrfToken = data.csrf_token;
      if (metaCsrf) metaCsrf.setAttribute("content", csrfToken);
    }
    if (!resp.ok || data.ok === false) {
      if (resp.status === 401 && data && data.locked === true && window.location.pathname === "/") {
        window.location.replace("/");
      }
      const err = new Error(trB(data.error || `${tx("Feilkode", "Error code")} ${resp.status}`));
      err.status = resp.status;
      err.serverData = data;
      err.retryAfterSec = Number(data.retry_after_sec || 0);
      throw err;
    }
    return data;
  }

  function formatCountdown(sec) {
    const s = Math.max(0, Math.floor(Number(sec) || 0));
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const r = s % 60;
    if (h > 0) {
      return `${h}:${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
    }
    return `${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
  }

  function formatDaysBitmask(mask) {
    if (mask === 127) return tx("Alle dager", "Every day");
    if (mask === 31) return tx("Man–Fre", "Mon–Fri");
    if (mask === 96) return tx("Helg", "Weekends");
    return getDayNames()
      .filter(([bit]) => (mask & bit) !== 0)
      .map(([, label]) => label)
      .join(", ");
  }

  // --- Media Session API for Låseskjerm på iOS, Android og PC ---
  function updateMediaSession(playing, artist, title, album, artworkSrc, seekable) {
    if (!("mediaSession" in navigator)) return;
    try {
      if (!playing) {
        navigator.mediaSession.playbackState = "none";
        return;
      }
      navigator.mediaSession.playbackState = "playing";
      if (typeof MediaMetadata !== "undefined") {
        const artwork = artworkSrc
          ? [{ src: artworkSrc, sizes: "512x512", type: artworkSrc.endsWith(".svg") ? "image/svg+xml" : "image/png" }]
          : [{ src: "/static/icons/icon-512.png?v=7.9", sizes: "512x512", type: "image/png" }];
        navigator.mediaSession.metadata = new MediaMetadata({
          title: title || "Midio",
          artist: artist || "Midio Hi-Fi",
          album: album || "",
          artwork,
        });
      }
      navigator.mediaSession.setActionHandler("stop", () => stopPlayback());
      navigator.mediaSession.setActionHandler("pause", () => stopPlayback());
      if (seekable) {
        navigator.mediaSession.setActionHandler("seekbackward", () => seekMedia(-15));
        navigator.mediaSession.setActionHandler("seekforward", () => seekMedia(30));
      } else {
        navigator.mediaSession.setActionHandler("seekbackward", null);
        navigator.mediaSession.setActionHandler("seekforward", null);
      }
    } catch (_err) {
      // Ignorer nettleserspesifikke MediaSession-begrensninger
    }
  }

  // --- CSP-sikker sømløs Hi-Fi rulletekst (marquee) for lange artist- og låttitler ---
  const MARQUEE_ELEMENT_IDS = ["now-artist", "now-title", "fs-now-artist", "fs-now-title"];

  function refreshMarqueeElement(el) {
    if (!el) return;
    const track = el.querySelector(".midio-marquee-track");
    const item = el.querySelector(".midio-marquee-item");
    if (!track || !item) return;

    const containerW = el.clientWidth;
    if (containerW <= 0) {
      return;
    }

    const wasScrolling = el.classList.contains("is-scrolling");
    const bareItemW = wasScrolling ? Math.max(0, item.offsetWidth - 48) : item.offsetWidth;
    const shouldScroll = bareItemW > containerW + 2;

    if (shouldScroll) {
      let clone = track.querySelector(".midio-marquee-clone");
      if (!clone) {
        clone = document.createElement("span");
        clone.className = "midio-marquee-clone";
        clone.setAttribute("aria-hidden", "true");
        clone.textContent = el.dataset.marqueeText || item.textContent || "";
        track.appendChild(clone);
      }
      const speedCls = bareItemW < 260 ? "marquee-fast" : bareItemW < 480 ? "marquee-med" : "marquee-slow";
      if (!wasScrolling || !el.classList.contains(speedCls)) {
        el.classList.remove("marquee-fast", "marquee-med", "marquee-slow");
        el.classList.add("is-scrolling", speedCls);
      }
    } else if (wasScrolling) {
      const clone = track.querySelector(".midio-marquee-clone");
      if (clone) clone.remove();
      el.classList.remove("is-scrolling", "marquee-fast", "marquee-med", "marquee-slow");
    }
  }

  function setMarqueeText(el, rawText) {
    if (!el) return;
    const text = String(rawText || "");
    if (el.dataset.marqueeText === text && el.querySelector(".midio-marquee-item")) {
      refreshMarqueeElement(el);
      return;
    }
    el.dataset.marqueeText = text;
    el.classList.remove("is-scrolling", "marquee-fast", "marquee-med", "marquee-slow");
    clearChildren(el);

    const track = document.createElement("span");
    track.className = "midio-marquee-track";
    const item = document.createElement("span");
    item.className = "midio-marquee-item";
    item.textContent = text;
    track.appendChild(item);
    el.appendChild(track);

    refreshMarqueeElement(el);
  }

  function refreshAllMarquees() {
    MARQUEE_ELEMENT_IDS.forEach((id) => {
      const el = document.getElementById(id);
      if (el) refreshMarqueeElement(el);
    });
  }

  function readMarqueePlainText(el) {
    if (!el) return "";
    if (el.dataset && typeof el.dataset.marqueeText === "string") {
      return el.dataset.marqueeText.trim();
    }
    const item = el.querySelector(".midio-marquee-item");
    return String((item ? item.textContent : el.textContent) || "").trim();
  }

  function applySafeArtwork(imgEl, phEl, primaryUrl, fallbackUrl) {
    if (!imgEl) return;
    const targetUrl = primaryUrl || fallbackUrl || "";
    if (!targetUrl) {
      imgEl.removeAttribute("data-art-src");
      imgEl.classList.add("hidden");
      if (phEl) phEl.classList.remove("hidden");
      return;
    }
    if (imgEl.getAttribute("data-art-src") !== targetUrl) {
      imgEl.setAttribute("data-art-src", targetUrl);
      imgEl.onerror = () => {
        if (fallbackUrl && imgEl.getAttribute("data-art-src") !== fallbackUrl) {
          imgEl.setAttribute("data-art-src", fallbackUrl);
          imgEl.src = fallbackUrl;
        } else {
          imgEl.classList.add("hidden");
          if (phEl) phEl.classList.remove("hidden");
        }
      };
      imgEl.src = targetUrl;
    }
    imgEl.classList.remove("hidden");
    if (phEl) phEl.classList.add("hidden");
  }

  // --- Oppdater UI med fersk spillerstatus ---
  function renderStatus(status) {
    if (!status) return;
    if (status.ui_build_id && window.MidioI18n?.checkBuildId) {
      if (window.MidioI18n.checkBuildId(status.ui_build_id)) return;
    }
    lastKnownStatus = status;
    const micModalEl = document.getElementById("mic-sync-modal");
    if (micModalEl && !micModalEl.classList.contains("hidden") && !micSyncRunning) {
      refreshMicSyncModalState();
    }
    if (status.tv_now_playing_viz) {
      syncTvVizUiState(String(status.tv_now_playing_viz));
    }
    if (status.tv_night_dim_mode) {
      syncTvNightDimUiState(String(status.tv_night_dim_mode));
    }
    const histBadge = document.getElementById("history-count-badge");
    if (histBadge && status.track_history_count != null) {
      const hCnt = Number(status.track_history_count) || 0;
      histBadge.textContent = String(hCnt);
      histBadge.classList.toggle("hidden", hCnt <= 0);
    }

    const devTitle = document.getElementById("device-title");
    if (devTitle && status.device_name) devTitle.textContent = status.device_name;

    const source = status.source || "idle";
    const isLocalDeviceAb = Boolean(status.local_device_playback && source === "audiobook");
    const localAbPaused = Boolean(isLocalDeviceAb && status.paused);
    const playing = Boolean(status.playing) && source !== "idle";
    const abSessionActive = playing || localAbPaused;

    const sourceLabel = document.getElementById("source-label");
    const sourceDot = document.getElementById("source-dot");
    const heroEq = document.getElementById("hero-eq");
    if (sourceLabel) sourceLabel.textContent = getSourceLabel(source);
    const ssInfo = status.atmosphere?.soundscape || {};
    const ssOnlyActive = !abSessionActive && Boolean(ssInfo.active);
    const anyAudioActive = abSessionActive || ssOnlyActive;

    if (sourceDot) {
      sourceDot.className = playing || ssOnlyActive
        ? "h-2 w-2 rounded-full bg-emerald-400 shadow-[0_0_8px_rgba(52,211,153,0.9)]"
        : localAbPaused
          ? "h-2 w-2 rounded-full bg-amber-400"
          : "h-2 w-2 rounded-full bg-zinc-500";
    }
    if (heroEq) {
      heroEq.className = playing || ssOnlyActive
        ? "eq-playing hidden h-2.5 shrink-0 items-end gap-0.5 sm:flex"
        : "eq-idle hidden h-2.5 shrink-0 items-end gap-0.5 sm:flex";
    }

    // Dynamic Island «Spiller nå» i topplinjen: skjult på «Lytt nå» (som har egen stor spiller) og i hvilemodus, vises på underfaner ved aktiv lyd
    const dynIsland = document.getElementById("top-dynamic-island");
    const fleetBtn = document.getElementById("fleet-switcher-btn");
    const searchBtnTop = document.getElementById("open-global-search-btn");
    const wasIslandHidden = Boolean(dynIsland?.classList.contains("hidden"));
    const showIsland = Boolean(anyAudioActive && activeMainView !== "listen");
    if (dynIsland) {
      dynIsland.classList.toggle("hidden", !showIsland);
      dynIsland.classList.toggle("flex", showIsland);
    }
    if (devTitle) {
      devTitle.classList.toggle("hidden", showIsland);
      devTitle.classList.toggle("md:block", showIsland);
    }
    if (fleetBtn) {
      fleetBtn.classList.toggle("hidden", showIsland);
      fleetBtn.classList.toggle("inline-flex", !showIsland);
      fleetBtn.classList.toggle("lg:inline-flex", showIsland);
    }
    if (searchBtnTop) {
      searchBtnTop.classList.toggle("hidden", showIsland);
      searchBtnTop.classList.toggle("flex", !showIsland);
      searchBtnTop.classList.toggle("sm:flex", showIsland);
    }
    if (showIsland && wasIslandHidden) {
      window.requestAnimationFrame(() => refreshAllMarquees());
    }

    const pillPlayBtn = document.getElementById("btn-stop-playback");
    const pillPlayIcon = document.getElementById("pill-play-icon");
    const pillStopIcon = document.getElementById("pill-stop-icon");
    const fsPlayBtn = document.getElementById("fs-btn-stop");
    const fsPlayIcon = document.getElementById("fs-play-icon");
    const fsStopIcon = document.getElementById("fs-stop-icon");
    const fsStopLbl = document.getElementById("fs-stop-label");
    const showStopOrPauseIcon = isLocalDeviceAb ? playing : anyAudioActive;
    const transportActionLabel = isLocalDeviceAb
      ? (playing ? tx("Pause", "Pause") : tx("Fortsett", "Resume"))
      : (anyAudioActive ? tx("Stopp", "Stop") : tx("Spill favoritt", "Play favorite"));
    if (pillPlayBtn) {
      pillPlayBtn.dataset.playing = showStopOrPauseIcon ? "1" : "0";
      pillPlayBtn.setAttribute("aria-label", transportActionLabel);
      pillPlayBtn.setAttribute("title", transportActionLabel);
    }
    if (isPlaybackStartingNow()) {
      pillPlayIcon?.classList.add("hidden");
      pillStopIcon?.classList.add("hidden");
      document.getElementById("pill-loading-spinner")?.classList.remove("hidden");
    } else {
      document.getElementById("pill-loading-spinner")?.classList.add("hidden");
      pillPlayIcon?.classList.toggle("hidden", showStopOrPauseIcon);
      pillStopIcon?.classList.toggle("hidden", !showStopOrPauseIcon);
    }
    if (fsPlayBtn) {
      fsPlayBtn.dataset.playing = showStopOrPauseIcon ? "1" : "0";
      fsPlayBtn.className = showStopOrPauseIcon
        ? "inline-flex h-14 items-center justify-center gap-2.5 rounded-full border border-rose-400/45 bg-gradient-to-r from-rose-500/25 to-rose-600/20 px-8 text-sm font-black uppercase tracking-wider text-rose-100 shadow-[0_12px_35px_rgba(244,63,94,0.25)] transition hover:border-rose-300 hover:from-rose-500/35 hover:to-rose-600/30 focus:outline-none focus:ring-2 focus:ring-amber-500"
        : "inline-flex h-14 items-center justify-center gap-2.5 rounded-full bg-gradient-to-r from-amber-400 to-amber-500 px-8 text-sm font-black uppercase tracking-wider text-zinc-950 shadow-[0_12px_35px_rgba(245,158,11,0.3)] transition hover:brightness-105 focus:outline-none focus:ring-2 focus:ring-amber-500";
    }
    fsPlayIcon?.classList.toggle("hidden", showStopOrPauseIcon);
    fsStopIcon?.classList.toggle("hidden", !showStopOrPauseIcon);
    if (fsStopLbl) {
      fsStopLbl.textContent = transportActionLabel;
    }

    const techBadge = document.getElementById("stream-tech-badge");
    const nowArtist = document.getElementById("now-artist");
    const nowTitle = document.getElementById("now-title");
    const nowAlbum = document.getElementById("now-album");
    const nowImg = document.getElementById("now-playing-img");
    const nowPh = document.getElementById("now-playing-placeholder");

    const station = status.station;
    const track = status.track || {};
    const isSeekable = abSessionActive && (source === "podcast" || source === "audiobook" || source === "library" || source === "nas" || source === "cd" || source === "video");

    let activeSlug = "";
    let mediaArtUrl = "";
    let fallbackLogoUrl = "";
    let stationBadgeUrl = "";
    let mediaArtist = "";
    let mediaTitle = "";
    let mediaAlbum = "";
    let fsHeaderSourceText = getSourceLabel(source);
    let fsArtistText = "";
    let fsTitleText = "";
    let fsAlbumText = "";

    if (abSessionActive) {
      if ((source === "radio" || source === "alarm") && station) {
        activeSlug = station.slug || "";
        const stName = station.name || tx("Nettradio", "Live Radio");
        const songArtist = String(track.song_artist || "").trim();
        const songTitle = String(track.song_title || "").trim();
        const songAlbum = String(track.song_album || "").trim();
        const progName = String(track.program_title || "").trim();
        const hasLiveSong = Boolean(songArtist && songTitle);

        const progTitle = trB(progName || track.title || station.subtitle || tx("Spiller direkte", "Playing live"));
        const rawDesc = trB(track.album || station.region || "");

        const barArtist =
          source === "alarm"
            ? (hasLiveSong ? `${tx("Vekkerklokke", "Alarm")} • ${songArtist} • ${stName}` : `${tx("Vekkerklokke", "Alarm")} • ${stName}`)
            : (hasLiveSong ? `${songArtist} • ${stName}` : stName);
        const barTitle = hasLiveSong ? songTitle : progTitle;
        const barAlbum = hasLiveSong
          ? [songAlbum, progName].filter(Boolean).join(" • ")
          : rawDesc;

        fsHeaderSourceText = `${getSourceLabel(source)} • ${stName}`;
        fsArtistText = hasLiveSong
          ? songArtist
          : (source === "alarm" ? `${tx("Vekkerklokke", "Alarm")} • ${stName}` : stName);
        fsTitleText = barTitle;
        fsAlbumText = hasLiveSong
          ? [songAlbum, progName, stName].filter(Boolean).join(" • ")
          : [rawDesc, progName && progName !== barTitle ? progName : ""].filter(Boolean).join(" • ");

        mediaArtist = hasLiveSong ? songArtist : stName;
        mediaTitle = barTitle;
        mediaAlbum = hasLiveSong ? [songAlbum, stName].filter(Boolean).join(" • ") : stName;

        setMarqueeText(nowArtist, barArtist);
        setMarqueeText(nowTitle, barTitle);
        if (nowAlbum) nowAlbum.textContent = barAlbum;
        if (techBadge) techBadge.textContent = `${station.codec || "AAC"} • ${station.bitrate || 192} kbps`;

        fallbackLogoUrl = station.logo_filename ? `/logos/${encodeURIComponent(station.logo_filename)}` : "";
        const liveArtUrl = String(track.live_artwork_url || "").trim();
        mediaArtUrl = liveArtUrl || fallbackLogoUrl;
        if (liveArtUrl && fallbackLogoUrl) {
          stationBadgeUrl = fallbackLogoUrl;
        }
        applySafeArtwork(nowImg, nowPh, mediaArtUrl, fallbackLogoUrl);
      } else if (source === "podcast" && station) {
        const podSeries = trB(station.name || track.artist || tx("Podkast", "Podcast"));
        const epTitle = trB(track.title || "Episode");
        const epDesc = trB(track.album || station.subtitle || "");
        mediaArtist = podSeries;
        mediaTitle = epTitle;
        mediaAlbum = epDesc;
        fsArtistText = podSeries;
        fsTitleText = epTitle;
        fsAlbumText = epDesc;

        setMarqueeText(nowArtist, podSeries);
        setMarqueeText(nowTitle, epTitle);
        if (nowAlbum) nowAlbum.textContent = epDesc;
        if (techBadge) techBadge.textContent = tx("PODKAST", "PODCAST");

        fallbackLogoUrl = station.logo_filename ? `/logos/${encodeURIComponent(station.logo_filename)}` : "";
        mediaArtUrl = fallbackLogoUrl;
        applySafeArtwork(nowImg, nowPh, mediaArtUrl, "");
      } else if (source === "audiobook") {
        const ab = status.audiobook || {};
        const abTitle = ab.title || track.title || tx("Lydbok", "Audiobook");
        const abAuthor = ab.author || track.artist || tx("Lydbok", "Audiobook");
        const chapIdx = Math.max(0, Number(ab.chapter_index) || 0);
        const chapTot = Math.max(1, Number(ab.chapter_count) || 1);
        const chapLbl = ab.chapter_title
          ? `${ab.chapter_title} (${chapIdx + 1}/${chapTot})`
          : `${tx("Kapittel", "Chapter")} ${chapIdx + 1}/${chapTot}`;
        const spdNum = Number(ab.playback_speed || 1);
        const spdTxt = `${spdNum % 1 === 0 ? spdNum.toFixed(1) : spdNum}×`;
        const profLbl = ab.profile_name ? ` • ${ab.profile_name}` : "";
        const devTag = isLocalDeviceAb ? ` • 📱 ${tx("Denne enheten", "This device")}` : "";

        mediaArtist = abAuthor;
        mediaTitle = abTitle;
        mediaAlbum = chapLbl;
        fsHeaderSourceText = `${getSourceLabel("audiobook")}${profLbl}${devTag}`;
        fsArtistText = ab.narrator ? `${abAuthor} • ${tx("Lest av", "Read by")} ${ab.narrator}` : abAuthor;
        fsTitleText = abTitle;
        fsAlbumText = chapLbl;

        setMarqueeText(nowArtist, `${abAuthor}${profLbl}`);
        setMarqueeText(nowTitle, abTitle);
        if (nowAlbum) nowAlbum.textContent = chapLbl;
        if (techBadge) {
          techBadge.textContent = isLocalDeviceAb
            ? `📱 ${tx("DENNE ENHETEN", "THIS DEVICE")} • ${spdTxt}`
            : `${tx("LYDBOK", "AUDIOBOOK")} • ${spdTxt}`;
        }

        const artToken = String(track.artwork_file || "").trim();
        fallbackLogoUrl = ab.cover_url || "";
        mediaArtUrl = fallbackLogoUrl || (artToken ? `/artwork/current?v=${encodeURIComponent(artToken)}` : "");
        applySafeArtwork(nowImg, nowPh, mediaArtUrl, fallbackLogoUrl);
      } else {
        const extArtist = trB(track.artist) || getSourceLabel(source) || tx("Trådløs lyd", "Wireless Audio");
        const extTitle = trB(track.title) || tx("Aktiv strømming", "Active stream");
        const extAlbum = trB(track.album || "");
        mediaArtist = extArtist;
        mediaTitle = extTitle;
        mediaAlbum = extAlbum;
        fsArtistText = extArtist;
        fsTitleText = extTitle;
        fsAlbumText = extAlbum;

        setMarqueeText(nowArtist, extArtist);
        setMarqueeText(nowTitle, extTitle);
        if (nowAlbum) nowAlbum.textContent = extAlbum;
        if (techBadge) {
          techBadge.textContent =
            source === "library" && station && station.codec
              ? `${station.codec} • Lossless`
              : getSourceLabel(source) || tx("Trådløs", "Wireless");
        }

        const liveArtUrl = String(track.live_artwork_url || "").trim();
        const artToken = String(track.artwork_file || "").trim();
        fallbackLogoUrl = liveArtUrl;
        mediaArtUrl = artToken
          ? `/artwork/current?v=${encodeURIComponent(artToken)}&t=${encodeURIComponent(`${extArtist}-${extTitle}-${extAlbum}`)}`
          : liveArtUrl;
        applySafeArtwork(nowImg, nowPh, mediaArtUrl, fallbackLogoUrl);
      }
    } else if (ssOnlyActive) {
      const ssNamesEn = {
        fireplace: "Cozy Fireplace",
        coastal_rain: "Coastal Rain",
        night_forest: "Nordic Night Forest",
        vinyl_warmth: "Analog Vinyl Warmth",
      };
      const ssArtist = tx("Nordisk Lydlandskap", "Nordic Soundscape");
      const ssTitle = (window.MidioI18n && window.MidioI18n.isEn())
        ? (ssNamesEn[ssInfo.mode] || ssInfo.label || "Soundscape")
        : (ssInfo.label || "Lydlandskap");
      const ssSub = tx("100 % lokal sanntidssyntese • Trykk Stopp for å skru av", "100% local real-time synthesis • Tap Stop to turn off");
      fsHeaderSourceText = ssArtist;
      fsArtistText = ssArtist;
      fsTitleText = ssTitle;
      fsAlbumText = ssSub;
      setMarqueeText(nowArtist, ssArtist);
      setMarqueeText(nowTitle, ssTitle);
      if (nowAlbum) nowAlbum.textContent = ssSub;
      if (techBadge) techBadge.textContent = "24 kHz • PCM";
      applySafeArtwork(nowImg, nowPh, "", "");
    } else {
      const idleArtist = tx("Ingen aktiv avspilling", "Nothing playing");
      const idleTitle = tx("Velg radio, podkast eller lokalt bibliotek", "Choose radio, podcast, or local library");
      const idleSub = tx("Sist startet kilde tar automatisk over", "Last started source takes over automatically");
      fsArtistText = idleArtist;
      fsTitleText = idleTitle;
      fsAlbumText = idleSub;

      setMarqueeText(nowArtist, idleArtist);
      setMarqueeText(nowTitle, idleTitle);
      if (nowAlbum) nowAlbum.textContent = idleSub;
      if (techBadge) techBadge.textContent = tx("Klar", "Ready");
      applySafeArtwork(nowImg, nowPh, "", "");
    }

    if (!isLocalDeviceAb) {
      updateMediaSession(playing, mediaArtist, mediaTitle, mediaAlbum, mediaArtUrl, isSeekable);
    }

    // Synkroniser Fullskjerm-spiller («Spilles nå»-visning med stort albumbilde & interaktiv tidslinje)
    const fsSourceDot = document.getElementById("fs-source-dot");
    const fsSourceLbl = document.getElementById("fs-source-label");
    const fsTechBadge = document.getElementById("fs-tech-badge");
    const fsHeroEq = document.getElementById("fs-hero-eq");
    const fsArtist = document.getElementById("fs-now-artist");
    const fsTitle = document.getElementById("fs-now-title");
    const fsAlbum = document.getElementById("fs-now-album");
    const fsImg = document.getElementById("fs-now-img");
    const fsPh = document.getElementById("fs-now-placeholder");
    const fsBackdrop = document.getElementById("fs-backdrop-img");
    const fsStationBadge = document.getElementById("fs-station-badge");

    if (fsSourceLbl) fsSourceLbl.textContent = fsHeaderSourceText;
    if (fsSourceDot) {
      fsSourceDot.className = playing
        ? "h-2 w-2 rounded-full bg-emerald-400 shadow-[0_0_8px_rgba(52,211,153,0.9)]"
        : "h-2 w-2 rounded-full bg-zinc-500";
    }
    if (fsTechBadge && techBadge) {
      const tbTxt = String(techBadge.textContent || "").trim();
      fsTechBadge.textContent = tbTxt;
      const isDup = tbTxt.toLowerCase() === String(fsHeaderSourceText || "").trim().toLowerCase();
      fsTechBadge.classList.toggle("sm:inline-block", !isDup && Boolean(tbTxt));
    }
    if (fsHeroEq) {
      fsHeroEq.className = playing
        ? "eq-playing flex h-4 shrink-0 items-end gap-0.5"
        : "eq-idle flex h-4 shrink-0 items-end gap-0.5";
    }
    setMarqueeText(fsArtist, fsArtistText);
    setMarqueeText(fsTitle, fsTitleText);
    if (fsAlbum) fsAlbum.textContent = fsAlbumText;

    applySafeArtwork(fsImg, fsPh, mediaArtUrl, fallbackLogoUrl);
    if (fsBackdrop) {
      const backdropTarget = mediaArtUrl || "/static/icons/icon-512.png?v=7.9";
      if (fsBackdrop.getAttribute("data-art-src") !== backdropTarget) {
        fsBackdrop.setAttribute("data-art-src", backdropTarget);
        fsBackdrop.src = backdropTarget;
      }
    }
    if (fsStationBadge) {
      if (stationBadgeUrl) {
        if (fsStationBadge.getAttribute("data-art-src") !== stationBadgeUrl) {
          fsStationBadge.setAttribute("data-art-src", stationBadgeUrl);
          fsStationBadge.src = stationBadgeUrl;
        }
        fsStationBadge.classList.remove("hidden");
      } else {
        fsStationBadge.classList.add("hidden");
      }
    }
    syncFullscreenVizStageVisibility();

    const fsNrkRestartBtn = document.getElementById("fs-nrk-restart-btn");
    if (fsNrkRestartBtn) {
      const isLiveNrk = Boolean(playing && source === "radio" && station && (station.nrk_channel_id || station.category === "nrk"));
      fsNrkRestartBtn.classList.toggle("hidden", !isLiveNrk);
    }

    const fsAbToolbar = document.getElementById("fs-audiobook-toolbar");
    if (fsAbToolbar) {
      const isAbPlaying = Boolean(abSessionActive && source === "audiobook");
      fsAbToolbar.classList.toggle("hidden", !isAbPlaying);
      fsAbToolbar.classList.toggle("flex", isAbPlaying);
      if (isAbPlaying) {
        const ab = status.audiobook || {};
        const spdNum = Number(ab.playback_speed || 1);
        const spdBtn = document.getElementById("fs-ab-speed-btn");
        if (spdBtn) spdBtn.textContent = `${spdNum % 1 === 0 ? spdNum.toFixed(1) : spdNum}×`;
        const eocBtn = document.getElementById("fs-ab-eoc-sleep-btn");
        if (eocBtn) {
          const eocOn = status.sleep_mode === "end_of_chapter";
          eocBtn.classList.toggle("bg-indigo-500", eocOn);
          eocBtn.classList.toggle("border-indigo-300", eocOn);
          eocBtn.classList.toggle("text-white", eocOn);
          eocBtn.classList.toggle("bg-white/[0.07]", !eocOn);
          eocBtn.classList.toggle("border-white/12", !eocOn);
          eocBtn.classList.toggle("text-zinc-200", !eocOn);
        }
        const handoffBtn = document.getElementById("fs-ab-handoff-btn");
        if (handoffBtn) {
          handoffBtn.classList.toggle("hidden", Boolean(abState.offlineOnTheGo));
          handoffBtn.textContent = isLocalDeviceAb
            ? tx("🏠 Hjemme", "🏠 Home")
            : tx("📱 Enhet", "📱 Device");
        }
      }
    }
    syncAudiobookLiveStatus(status);

    const lineinPill = document.getElementById("radio-linein-pill-btn");
    if (lineinPill && status.line_in) {
      const avail = Boolean(status.line_in.available);
      lineinPill.classList.toggle("hidden", !avail);
      const activeLi = Boolean(playing && source === "line_in");
      lineinPill.classList.toggle("bg-amber-500", activeLi);
      lineinPill.classList.toggle("text-zinc-950", activeLi);
      lineinPill.classList.toggle("bg-purple-500/15", !activeLi);
      lineinPill.classList.toggle("text-purple-200", !activeLi);
    }

    // Spoling og fremdriftslinje for podkast / lokale filer (både bunnpanel og fullskjerm-slider)
    const seekBox = document.getElementById("seek-controls");
    const progBox = document.getElementById("media-progress-box");
    const progBar = document.getElementById("now-progress-bar");
    const posText = document.getElementById("now-pos-text");
    const durText = document.getElementById("now-dur-text");
    const fsSeekBox = document.getElementById("fs-seek-box");
    const fsLiveBox = document.getElementById("fs-live-box");
    const fsLiveDot = document.getElementById("fs-live-dot");
    const fsLiveTxt = document.getElementById("fs-live-text");
    const fsSeekSlider = document.getElementById("fs-seek-slider");
    const fsPosText = document.getElementById("fs-pos-text");
    const fsRemText = document.getElementById("fs-rem-text");
    const fsDurText = document.getElementById("fs-dur-text");
    const fsSeekLeft = document.getElementById("fs-seek-left");
    const fsSeekRight = document.getElementById("fs-seek-right");

    const pos = Math.max(0, Number(status.media_position_sec) || 0);
    const dur = Math.max(0, Number(status.media_duration_sec) || 0);

    if (seekBox) {
      seekBox.classList.toggle("hidden", !isSeekable);
      seekBox.classList.toggle("xl:flex", isSeekable);
    }
    updateSpatialListenView(status, mediaArtUrl);
    if (fsSeekLeft && fsSeekRight) {
      fsSeekLeft.classList.toggle("hidden", !isSeekable);
      fsSeekLeft.classList.toggle("flex", isSeekable);
      fsSeekRight.classList.toggle("hidden", !isSeekable);
      fsSeekRight.classList.toggle("flex", isSeekable);
    }
    if (fsSeekBox && fsLiveBox) {
      fsSeekBox.classList.toggle("hidden", !isSeekable);
      fsLiveBox.classList.toggle("hidden", isSeekable);
      fsLiveBox.classList.toggle("flex", !isSeekable);
      if (!isSeekable) {
        if (fsLiveDot) {
          fsLiveDot.className = playing ? "h-2 w-2 animate-pulse rounded-full bg-emerald-400" : "h-2 w-2 rounded-full bg-zinc-500";
        }
        if (fsLiveTxt) {
          fsLiveTxt.textContent = playing ? tx("DIREKTESENDING", "LIVE STREAM") : tx("KLAR", "READY");
        }
      } else if (fsSeekSlider && fsPosText && fsDurText) {
        const sliderMax = dur > 0 ? dur : Math.max(100, pos + 60);
        fsSeekSlider.max = String(sliderMax);
        if (!fsSeekDragging) {
          fsSeekSlider.value = String(Math.min(sliderMax, pos));
          fsPosText.textContent = formatCountdown(pos);
          if (fsRemText) {
            fsRemText.textContent = dur > pos ? `-${formatCountdown(dur - pos)}` : "";
          }
        }
        fsDurText.textContent = dur > 0 ? formatCountdown(dur) : "--:--";
      }
    }

    if (progBox && progBar && posText && durText) {
      if (isSeekable && (dur > 0 || pos > 0)) {
        progBox.classList.remove("hidden");
        progBar.max = dur > 0 ? dur : Math.max(100, pos + 60);
        progBar.value = Math.min(progBar.max, pos);
        posText.textContent = formatCountdown(pos);
        durText.textContent = dur > 0 ? formatCountdown(dur) : "--:--";
      } else {
        progBox.classList.add("hidden");
      }
    }

    // Marker aktiv kanal i kortene
    currentPlayingSlug = activeSlug;
    syncFullscreenFavoriteBtn();
    document.querySelectorAll("[data-playing-dot]").forEach((dot) => {
      const slug = dot.getAttribute("data-playing-dot");
      if (slug && slug === activeSlug) {
        dot.classList.remove("hidden");
        dot.classList.add("flex");
      } else {
        dot.classList.add("hidden");
        dot.classList.remove("flex");
      }
    });
    document.querySelectorAll("[data-station-card]").forEach((card) => {
      const slug = card.getAttribute("data-station-card");
      if (slug && slug === activeSlug) {
        card.classList.add("station-active-ring");
      } else {
        card.classList.remove("station-active-ring");
      }
    });

    // Volum og mute (synkroniser desktop bunnpanel, mobil popup og fullskjerm-spiller)
    if (typeof status.volume === "number" && !volumeDebounce) {
      currentVolume = status.volume;
      const slider = document.getElementById("volume-slider");
      const mobSlider = document.getElementById("mobile-volume-slider");
      const fsVolSlider = document.getElementById("fs-volume-slider");
      const volVal = document.getElementById("volume-value");
      const mobVolVal = document.getElementById("mobile-volume-value");
      const fsVolVal = document.getElementById("fs-volume-value");
      if (slider) slider.value = String(currentVolume);
      if (mobSlider) mobSlider.value = String(currentVolume);
      if (fsVolSlider) fsVolSlider.value = String(currentVolume);
      if (volVal) volVal.textContent = `${currentVolume} %`;
      if (mobVolVal) mobVolVal.textContent = `${currentVolume} %`;
      if (fsVolVal) fsVolVal.textContent = `${currentVolume} %`;
    }
    currentMuted = Boolean(status.muted);
    const muteBtn = document.getElementById("btn-mute-toggle");
    const mobMuteBtn = document.getElementById("mobile-mute-btn");
    const fsMuteBtn = document.getElementById("fs-btn-mute");
    const muteLabel = document.getElementById("mute-label");
    const muteIconSound = document.getElementById("mute-icon-sound");
    const muteIconMuted = document.getElementById("mute-icon-muted");
    const muteText = currentMuted ? tx("Lyd på", "Unmute") : tx("Demp", "Mute");
    if (muteLabel) muteLabel.textContent = muteText;
    if (mobMuteBtn) {
      mobMuteBtn.textContent = muteText;
      mobMuteBtn.className = currentMuted
        ? "rounded-lg border border-rose-400/55 bg-rose-500/20 px-2.5 py-1 text-[11px] font-extrabold text-rose-200 transition"
        : "rounded-lg border border-white/10 bg-white/[0.06] px-2.5 py-1 text-[11px] font-bold text-zinc-200 transition hover:border-amber-400/50";
    }
    if (fsMuteBtn) {
      fsMuteBtn.textContent = muteText;
      fsMuteBtn.className = currentMuted
        ? "rounded-xl border border-rose-400/55 bg-rose-500/20 px-3 py-1.5 text-xs font-extrabold text-rose-200 transition"
        : "rounded-xl border border-white/10 bg-white/[0.06] px-3 py-1.5 text-xs font-bold text-zinc-200 transition hover:border-amber-400/50";
    }
    if (muteIconSound && muteIconMuted) {
      muteIconSound.classList.toggle("hidden", currentMuted);
      muteIconMuted.classList.toggle("hidden", !currentMuted);
    }
    if (muteBtn) {
      muteBtn.className = currentMuted
        ? "flex items-center gap-1.5 rounded-xl border border-rose-400/55 bg-rose-500/20 px-2.5 py-1 text-xs font-extrabold text-rose-200 transition hover:bg-rose-500/30 focus:outline-none focus:ring-2 focus:ring-amber-500"
        : "flex items-center gap-1.5 rounded-xl px-2 py-1 text-xs font-bold text-zinc-200 transition hover:bg-white/10 focus:outline-none focus:ring-2 focus:ring-amber-500";
    }

    // Sleep-timer badge
    const sleepRem = Number(status.sleep_remaining_sec) || 0;
    const sleepBadge = document.getElementById("sleep-badge");
    const sleepCount = document.getElementById("sleep-countdown");
    if (sleepBadge && sleepCount) {
      if (sleepRem > 0) {
        sleepBadge.classList.remove("hidden");
        sleepBadge.classList.add("inline-flex");
        sleepCount.textContent = formatCountdown(sleepRem);
      } else {
        sleepBadge.classList.add("hidden");
        sleepBadge.classList.remove("inline-flex");
      }
    }

    // Enhetsidentitet (.local) i topplinje og Flåte-meny
    if (status.device_identity) {
      const hLoc = status.device_identity.hostname_local || "";
      const pillLbl = document.getElementById("fleet-host-pill-label");
      const selfHost = document.getElementById("fleet-self-host");
      const selfTitle = document.getElementById("fleet-self-title");
      if (pillLbl && hLoc) pillLbl.textContent = hLoc;
      if (selfHost && hLoc) selfHost.textContent = hLoc;
      if (selfTitle) selfTitle.textContent = status.device_name || status.device_identity.display_name || "Midio";
    }

    // DSP / 10-bånds EQ & Auto-Loudness
    if (status.dsp) {
      renderEqAndDspState(status.dsp);
    }

    // Lydsynk (HDMI ↔ AirPlay 2 / Bluetooth)
    if (status.audio_sync) {
      renderAudioSync(status.audio_sync);
    }

    // Rom-scener
    if (Array.isArray(status.room_presets)) {
      renderRoomPresetsBar(status.room_presets, Boolean(status.multiroom_active));
    }

    // AirPlay 2 Multi-rom høyttalere
    if (Array.isArray(status.airplay_speakers)) {
      renderMultiroomSpeakers(status.airplay_speakers, Boolean(status.multiroom_active));
    }

    // TV / Video-mottakere, Hvileskjermkort, Aktiv HDMI-kinofilm og HDMI-status
    if (status.tv) {
      renderTvStatus(status.tv);
      if (status.tv.widgets) {
        renderTvWidgetsSummary(status.tv.widgets);
      }
    }
    renderTvMovieRemote(status.tv_movie || null);
    if (status.dvd) {
      const prevHadDvd = Boolean(movieState.dvd?.disc_present);
      movieState.dvd = status.dvd;
      if (status.dvd_rip) {
        movieState.dvdRip = status.dvd_rip;
      }
      renderDvdCards(movieState.dvd, movieState.dvdRip);
      if (Boolean(status.dvd.disc_present) !== prevHadDvd) {
        renderMoviesCatalog();
      }
      if (movieState.dvdRip?.active) {
        ensureDvdRipPoller();
      }
    }

    // Bluetooth-hurtigindikator nederst i Spiller-cockpit
    if (status.bluetooth) {
      const btDot = document.getElementById("cockpit-bt-dot");
      const btLbl = document.getElementById("cockpit-bt-label");
      const btDevs = Array.isArray(status.bluetooth.devices) ? status.bluetooth.devices : [];
      const connectedCount = btDevs.filter((d) => d.connected).length;
      if (btDot && btLbl) {
        if (status.bluetooth.pairing_active) {
          btDot.className = "h-1.5 w-1.5 animate-ping rounded-full bg-amber-400";
          btLbl.textContent = tx("Bluetooth (Paring åpen)", "Bluetooth (Pairing open)");
        } else if (connectedCount > 0) {
          btDot.className = "h-1.5 w-1.5 rounded-full bg-emerald-400";
          btLbl.textContent = `Bluetooth (${connectedCount} ${tx("på", "on")})`;
        } else {
          btDot.className = "h-1.5 w-1.5 rounded-full bg-amber-400";
          btLbl.textContent = "Bluetooth";
        }
      }
    }

    // Synkroniser etiketter og lokal lyd i nettleseren på denne enheten (hvis aktivert)
    updateBrowserAudioUi();
    syncEighthGenLiveStatus(status);
    syncThemeLivePanels(status);
    syncModularHomeFromStatus(status);
    syncBrowserAudioPlayback(status);
  }

  function computeStreamIdentity(status) {
    if (!status || !status.playing) return "";
    const src = status.source || "idle";
    if (!["radio", "podcast", "library", "alarm"].includes(src)) return "";
    if (src === "radio" || src === "alarm") {
      const slug = (status.station && status.station.slug) || "alarm";
      return `${src}:${slug}:${status.alarm_fallback_active ? "fb" : "live"}`;
    }
    if (src === "podcast") {
      const uid = (status.podcast && status.podcast.episode_uid) || (status.track && status.track.title) || "ep";
      return `podcast:${uid}`;
    }
    if (src === "library") {
      return `library:${(status.track && status.track.title) || "track"}`;
    }
    return "";
  }

  function setBrowserAudioProgress(isBuffering, text = "") {
    browserAudioBuffering = isBuffering;
    const prog = document.getElementById("browser-audio-progress");
    const progTxt = document.getElementById("browser-audio-progress-text");
    if (prog) prog.classList.toggle("hidden", !isBuffering);
    if (progTxt && text) progTxt.textContent = text;
    updateBrowserAudioUi();
  }

  function stopBrowserAudioElement() {
    const audioEl = document.getElementById("browser-local-audio");
    activeBrowserStreamKey = "";
    browserAudioBuffering = false;
    document.getElementById("browser-audio-progress")?.classList.add("hidden");
    if (!audioEl) return;
    try {
      audioEl.pause();
      audioEl.removeAttribute("src");
      audioEl.load();
    } catch (_e) {
      // Stille
    }
  }

  function hasActiveRemoteRooms() {
    return (
      Array.isArray(latestSpeakersCache) &&
      latestSpeakersCache.some((s) => s.selected && (s.type === "AirPlay 2" || s.type === "Bluetooth"))
    );
  }

  function updateBottomSpeakersButton() {
    const btn = document.getElementById("toggle-speakers-popover-btn");
    const lbl = document.getElementById("speakers-btn-label");
    const icon = document.getElementById("speakers-btn-icon");
    const spin = document.getElementById("speakers-btn-spinner");
    if (!btn || !lbl) return;

    const isBusy = pendingSpeakerOps.size > 0 || pendingRoomPresetId !== null || browserAudioBuffering;
    const remoteSelected = Array.isArray(latestSpeakersCache)
      ? latestSpeakersCache.filter((s) => s.selected && (s.type === "AirPlay 2" || s.type === "Bluetooth"))
      : [];

    icon?.classList.toggle("hidden", isBusy);
    spin?.classList.toggle("hidden", !isBusy);

    if (isBusy) {
      lbl.textContent = tx("Kobler...", "Linking...");
    } else if (browserAudioMode === "only") {
      lbl.textContent = tx("Kun her", "Only here");
    } else if (browserAudioMode === "both" && remoteSelected.length > 0) {
      lbl.textContent = tx(`Her + ${remoteSelected.length} på`, `Here + ${remoteSelected.length} on`);
    } else if (browserAudioMode === "both") {
      lbl.textContent = tx("Her + Pi", "Here + Pi");
    } else if (remoteSelected.length === 1) {
      const one = remoteSelected[0];
      lbl.textContent = one.type === "Bluetooth" ? `BT • ${trB(one.name)}` : trB(one.name);
    } else if (remoteSelected.length > 1) {
      const hasAp = remoteSelected.some((s) => s.type === "AirPlay 2");
      const hasBt = remoteSelected.some((s) => s.type === "Bluetooth");
      lbl.textContent =
        hasAp && hasBt
          ? tx(`${remoteSelected.length} på (AirPlay + BT)`, `${remoteSelected.length} on (AirPlay + BT)`)
          : tx(`${remoteSelected.length} høyttalere på`, `${remoteSelected.length} speakers on`);
    } else {
      lbl.textContent = tx("Høyttalere", "Speakers");
    }

    const popOpen = !document.getElementById("speakers-popover")?.classList.contains("hidden");
    const extraActive = remoteSelected.length > 0 || browserAudioMode !== "off";
    const countBadge = document.getElementById("speakers-count-badge");
    if (countBadge) {
      if (remoteSelected.length > 0) {
        countBadge.textContent = String(remoteSelected.length);
        countBadge.classList.remove("hidden");
      } else if (browserAudioMode !== "off") {
        countBadge.textContent = "1";
        countBadge.classList.remove("hidden");
      } else {
        countBadge.classList.add("hidden");
      }
    }
    const fsSpBtn = document.getElementById("fs-open-speakers-btn");
    const fsSpLbl = document.getElementById("fs-speakers-label");
    if (fsSpLbl) fsSpLbl.textContent = lbl.textContent;
    if (fsSpBtn) {
      fsSpBtn.className = extraActive
        ? "inline-flex items-center gap-2 rounded-2xl border border-emerald-400/60 bg-emerald-500/20 px-4 py-2.5 text-xs font-extrabold text-emerald-200 shadow-md transition hover:border-emerald-300 hover:bg-emerald-500/30"
        : "inline-flex items-center gap-2 rounded-2xl border border-amber-400/45 bg-amber-500/15 px-4 py-2.5 text-xs font-extrabold text-amber-200 shadow-md transition hover:border-amber-400 hover:bg-amber-500/25";
    }
    if (popOpen) {
      btn.className =
        "relative inline-flex h-9 w-9 items-center justify-center gap-1.5 rounded-full border border-amber-300 bg-amber-400 text-[11px] font-black text-zinc-950 shadow-lg transition focus:outline-none focus:ring-2 focus:ring-amber-500 md:w-auto md:px-3";
      if (icon) icon.setAttribute("class", "h-4 w-4 shrink-0 text-zinc-950");
    } else if (extraActive) {
      btn.className =
        "relative inline-flex h-9 w-9 items-center justify-center gap-1.5 rounded-full border border-emerald-400/55 bg-emerald-500/20 text-[11px] font-extrabold text-emerald-200 transition hover:border-emerald-300 hover:bg-emerald-500/30 focus:outline-none focus:ring-2 focus:ring-amber-500 md:w-auto md:px-3";
      if (icon) icon.setAttribute("class", "h-4 w-4 shrink-0 text-emerald-300");
    } else {
      btn.className =
        "relative inline-flex h-9 w-9 items-center justify-center gap-1.5 rounded-full border border-white/10 bg-white/[0.07] text-[11px] font-extrabold text-zinc-100 transition hover:border-amber-400/50 hover:bg-white/[0.14] focus:outline-none focus:ring-2 focus:ring-amber-500 md:w-auto md:px-3";
      if (icon) icon.setAttribute("class", "h-4 w-4 shrink-0 text-amber-400");
    }
  }

  function updateBrowserAudioUi() {
    const roomsOn = hasActiveRemoteRooms();
    const badge = document.getElementById("browser-audio-badge");
    if (badge) {
      clearChildren(badge);
      if (browserAudioBuffering) {
        const wrap = el("span", "inline-flex items-center gap-1.5");
        wrap.appendChild(createSpinnerSvg("h-3 w-3 animate-spin text-amber-300"));
        wrap.appendChild(el("span", "", tx("Kobler til...", "Connecting...")));
        badge.appendChild(wrap);
        badge.className = "rounded-full border border-amber-400/55 bg-amber-500/20 px-2 py-0.5 text-[10px] font-extrabold text-amber-200";
      } else if (browserAudioMode === "only") {
        badge.textContent = tx("Spiller kun her", "Playing here only");
        badge.className = "rounded-full border border-emerald-400/50 bg-emerald-500/20 px-2 py-0.5 text-[10px] font-extrabold text-emerald-300";
      } else if (browserAudioMode === "both") {
        badge.textContent = roomsOn ? tx("Her + Pi/Rom", "Here + Pi/Rooms") : tx("Her + Pi", "Here + Pi");
        badge.className = "rounded-full border border-amber-400/50 bg-amber-500/20 px-2 py-0.5 text-[10px] font-extrabold text-amber-300";
      } else {
        badge.textContent = tx("Av", "Off");
        badge.className = "rounded-full border border-white/10 bg-white/[0.05] px-2 py-0.5 text-[10px] font-bold text-zinc-400";
      }
    }
    document.querySelectorAll(".browser-audio-btn").forEach((btn) => {
      const mode = btn.getAttribute("data-browser-audio");
      const active = mode === browserAudioMode;
      if (mode === "off") {
        btn.textContent = tx("Av", "Off");
      } else if (mode === "only") {
        btn.textContent = tx("Kun her", "Only here");
      } else if (mode === "both") {
        btn.textContent = tx("Begge", "Both");
      }
      btn.className = active
        ? "browser-audio-btn rounded-lg bg-amber-500 py-1.5 text-[11px] font-extrabold text-zinc-950 shadow"
        : "browser-audio-btn rounded-lg py-1.5 text-[11px] font-bold text-zinc-300 transition hover:bg-white/[0.08] hover:text-white";
    });
    updateBottomSpeakersButton();
  }

  function syncBrowserAudioPlayback(status, forceRestart = false) {
    const audioEl = document.getElementById("browser-local-audio");
    if (!audioEl) return;
    audioEl.volume = Math.max(0, Math.min(1, currentVolume / 100));

    if (browserAudioMode === "off") {
      if (activeBrowserStreamKey || !audioEl.paused) {
        stopBrowserAudioElement();
      }
      return;
    }

    const ident = computeStreamIdentity(status);
    if (!ident) {
      if (activeBrowserStreamKey || !audioEl.paused) {
        stopBrowserAudioElement();
      }
      setBrowserAudioProgress(false);
      if (status && status.playing && ["airplay", "spotify", "bluetooth"].includes(status.source)) {
        const badge = document.getElementById("browser-audio-badge");
        if (badge) badge.textContent = tx("Kun på Pi (ekstern kilde)", "Pi only (external source)");
      }
      return;
    }

    if (forceRestart || ident !== activeBrowserStreamKey || audioEl.paused) {
      activeBrowserStreamKey = ident;
      setBrowserAudioProgress(true, tx("Buffrer direkte lydstrøm til denne enheten...", "Buffering direct audio stream to this device..."));
      audioEl.src = `/api/player/browser-stream?t=${Date.now()}`;
      const startPos = status.source === "podcast" ? Math.max(0, Number(status.media_position_sec) || 0) : 0;
      if (startPos > 3) {
        const onMeta = () => {
          try {
            audioEl.currentTime = startPos;
          } catch (_e) {
            // Stille hvis strømmen ikke støtter seek ennå
          }
          audioEl.removeEventListener("loadedmetadata", onMeta);
        };
        audioEl.addEventListener("loadedmetadata", onMeta);
      }
      audioEl.play().catch(() => {
        setBrowserAudioProgress(false);
        showToast(tx("Trykk på en kanal eller «Kun her» én gang for å gi nettleseren lydtillatelse.", "Tap a station or 'Here Only' once to allow browser audio playback."), true);
      });
    }
  }

  async function setBrowserAudioMode(nextMode) {
    const prevMode = browserAudioMode;
    const roomsOn = hasActiveRemoteRooms();
    browserAudioMode = nextMode;
    updateBrowserAudioUi();

    if (nextMode === "off") {
      setBrowserAudioProgress(
        true,
        roomsOn
          ? tx("Bytter lyd tilbake til Pi og valgte rom...", "Switching audio back to Pi and selected rooms...")
          : tx("Bytter lyd tilbake til kun Pi...", "Switching audio back to Pi only...")
      );
      stopBrowserAudioElement();
      if (prevMode === "only" && currentMuted) {
        await pushVolume(currentVolume, false);
      }
      setBrowserAudioProgress(false);
      showToast(
        roomsOn
          ? tx("Lyd spilles nå på Pi og valgte rom.", "Audio now plays on Pi and selected rooms.")
          : tx("Lyd spilles nå kun på Pi.", "Audio now plays on Pi only.")
      );
      return;
    }

    if (nextMode === "only") {
      setBrowserAudioProgress(true, tx("Demper Pi og starter lyd på denne enheten...", "Muting Pi and starting audio on this device..."));
      showProgressToast(tx("Kobler lyd til denne enheten...", "Routing audio to this device..."));
      await pushVolume(currentVolume, true);
      syncBrowserAudioPlayback(lastKnownStatus, true);
      if (!computeStreamIdentity(lastKnownStatus)) {
        setBrowserAudioProgress(false);
        showToast(tx("Klar til å spille kun på denne enheten (velg en kanal/podkast).", "Ready to play on this device only (select a station/podcast)."));
      }
      return;
    }

    if (nextMode === "both") {
      setBrowserAudioProgress(
        true,
        roomsOn
          ? tx("Starter lyd her, på Pi og i valgte rom...", "Starting audio here, on Pi, and in selected rooms...")
          : tx("Starter lyd både her og på Pi...", "Starting audio both here and on Pi...")
      );
      showProgressToast(
        roomsOn
          ? tx("Kobler lyd til denne enheten, Pi og valgte rom...", "Routing audio to this device, Pi, and selected rooms...")
          : tx("Kobler lyd til både denne enheten og Pi...", "Routing audio to both this device and Pi...")
      );
      if (currentMuted) {
        await pushVolume(currentVolume, false);
      }
      syncBrowserAudioPlayback(lastKnownStatus, true);
      if (!computeStreamIdentity(lastKnownStatus)) {
        setBrowserAudioProgress(false);
        showToast(
          roomsOn
            ? tx("Klar til å spille her, på Pi og i valgte rom.", "Ready to play here, on Pi, and in selected rooms.")
            : tx("Klar til å spille både her og på Pi.", "Ready to play both here and on Pi.")
        );
      }
    }
  }

  let eqDraggingBandIdx = -1;
  let eqUserSelectedOutputKey = "";
  let eqPushDebounceTimer = null;
  let latestEqBands = [0, 0, 0, 0, 0, 0, 0, 0, 0, 0];
  let latestLoudnessEnabled = true;

  function buildSmoothEqSvgPath(bands) {
    const vals = Array.isArray(bands) && bands.length === 10 ? bands : [0, 0, 0, 0, 0, 0, 0, 0, 0, 0];
    const pts = vals.map((db, i) => {
      const clamped = Math.max(-13.5, Math.min(13.5, Number(db) || 0));
      const x = 18 + i * (324 / 9);
      const y = 32 - clamped * 2.05;
      return [x, y];
    });
    let d = `M ${pts[0][0].toFixed(1)} ${pts[0][1].toFixed(1)}`;
    for (let i = 0; i < pts.length - 1; i += 1) {
      const [x0, y0] = pts[i];
      const [x1, y1] = pts[i + 1];
      const mx = ((x0 + x1) / 2).toFixed(1);
      d += ` C ${mx} ${y0.toFixed(1)}, ${mx} ${y1.toFixed(1)}, ${x1.toFixed(1)} ${y1.toFixed(1)}`;
    }
    return { strokePath: d, fillPath: `${d} L 342 64 L 18 64 Z` };
  }

  function drawEqResponseSvg(baseBands, effectiveBands) {
    const baseEl = document.getElementById("eq-curve-base");
    const fillEl = document.getElementById("eq-curve-fill");
    const effEl = document.getElementById("eq-curve-effective");
    if (!baseEl || !fillEl) return;
    const basePaths = buildSmoothEqSvgPath(baseBands);
    baseEl.setAttribute("d", basePaths.strokePath);
    fillEl.setAttribute("d", basePaths.fillPath);
    if (effEl) {
      const effPaths = buildSmoothEqSvgPath(effectiveBands || baseBands);
      effEl.setAttribute("d", effPaths.strokePath);
    }
  }

  function renderDspState(activeProfile) {
    const label = document.getElementById("dsp-active-label");
    if (label) label.textContent = getDspLabel(activeProfile);
    document.querySelectorAll(".dsp-btn").forEach((btn) => {
      const prof = btn.getAttribute("data-dsp-profile");
      const active = prof === activeProfile;
      btn.className = active
        ? "dsp-btn rounded-xl bg-amber-500 py-1.5 text-[11px] font-extrabold text-zinc-950 shadow"
        : "dsp-btn rounded-xl py-1.5 text-[11px] font-bold text-zinc-300 transition hover:bg-white/[0.07] hover:text-white";
    });
  }

  function renderEqAndDspState(dsp) {
    if (!dsp || typeof dsp !== "object") return;
    if (dsp.profile) renderDspState(dsp.profile);

    const outSelect = document.getElementById("eq-output-select");
    if (outSelect && Array.isArray(dsp.known_outputs) && dsp.known_outputs.length) {
      const prevVal = eqUserSelectedOutputKey || dsp.output_key || outSelect.value;
      const curKeys = Array.from(outSelect.options).map((o) => `${o.value}:${o.textContent}`).join("|");
      const nextKeys = dsp.known_outputs.map((o) => `${o.key}:${o.label}`).join("|");
      if (curKeys !== nextKeys) {
        clearChildren(outSelect);
        dsp.known_outputs.forEach((o) => {
          const opt = document.createElement("option");
          opt.value = o.key;
          opt.textContent = trB(o.label);
          outSelect.appendChild(opt);
        });
      }
      if (prevVal && Array.from(outSelect.options).some((o) => o.value === prevVal)) {
        outSelect.value = prevVal;
      } else if (dsp.output_key) {
        outSelect.value = dsp.output_key;
      }
    }

    // Ikke overskriv faderne med en annen utgang hvis brukeren nettopp redigerer en bestemt utgang
    if (eqUserSelectedOutputKey && dsp.output_key && dsp.output_key !== eqUserSelectedOutputKey) {
      return;
    }

    if (Array.isArray(dsp.bands_db) && dsp.bands_db.length === 10) {
      latestEqBands = dsp.bands_db.map((v) => Number(v) || 0);
      latestEqBands.forEach((db, idx) => {
        if (eqDraggingBandIdx === idx) return;
        const input = document.querySelector(`input[data-eq-band="${idx}"]`);
        const valSpan = document.querySelector(`span[data-eq-val="${idx}"]`);
        if (input) input.value = String(db);
        if (valSpan) {
          const fmt = db > 0.05 ? `+${db.toFixed(db % 1 === 0 ? 0 : 1)}` : db < -0.05 ? db.toFixed(db % 1 === 0 ? 0 : 1) : "0";
          valSpan.textContent = fmt;
        }
      });
      drawEqResponseSvg(latestEqBands, dsp.effective_bands_db || latestEqBands);
    }

    const preampBadge = document.getElementById("eq-preamp-badge");
    if (preampBadge && dsp.preamp_db != null) {
      const pre = Number(dsp.preamp_db) || 0;
      preampBadge.textContent = pre < -0.05 ? `${tx("Anti-klipp:", "Anti-clip:")} ${pre.toFixed(1)} dB` : "0.0 dB";
    }

    const loudCb = document.getElementById("eq-loudness-cb");
    if (loudCb && dsp.loudness_enabled != null) {
      latestLoudnessEnabled = Boolean(dsp.loudness_enabled);
      loudCb.checked = latestLoudnessEnabled;
    }
    const loudBadge = document.getElementById("eq-loudness-badge");
    if (loudBadge) {
      loudBadge.classList.toggle("hidden", !dsp.loudness_active_now);
    }
    const engineSub = document.getElementById("eq-engine-sub");
    if (engineSub && dsp.engine) {
      engineSub.textContent =
        dsp.engine === "pipewire_biquad"
          ? tx("10-bånds PipeWire Sanntids-EQ (alle kilder)", "10-Band PipeWire Real-Time EQ (all sources)")
          : tx("10-bånds Hi-Fi Equalizer", "10-Band Hi-Fi Equalizer");
    }
  }

  function renderRoomPresetsBar(presets, multiroomActive) {
    const bar = document.getElementById("room-presets-bar");
    if (!bar) return;
    latestPresetsCache = presets;
    latestMultiroomActive = multiroomActive;

    const lang = window.MidioI18n ? window.MidioI18n.getLang() : "nb";
    const sig = JSON.stringify({ presets, multiroomActive, pendingRoomPresetId, lang });
    if (sig === lastPresetsSignature) return;
    lastPresetsSignature = sig;

    clearChildren(bar);
    const anyPresetBusy = pendingRoomPresetId !== null;

    // Alltid hurtigknapp for "Kun Pi" (kobler fra alle AirPlay 2-rom)
    const isLocalPending = pendingRoomPresetId === 0;
    const localChip = el(
      "button",
      isLocalPending
        ? "inline-flex items-center gap-1.5 rounded-xl border border-amber-400/70 bg-amber-500/25 px-2.5 py-1 text-[11px] font-extrabold text-amber-100"
        : !multiroomActive
          ? "rounded-xl border border-amber-400/60 bg-amber-500/20 px-2.5 py-1 text-[11px] font-extrabold text-amber-200"
          : "rounded-xl border border-white/10 bg-white/[0.04] px-2.5 py-1 text-[11px] font-semibold text-zinc-300 transition hover:bg-white/10"
    );
    localChip.type = "button";
    localChip.disabled = anyPresetBusy;
    if (isLocalPending) {
      localChip.appendChild(createSpinnerSvg("h-3 w-3 animate-spin text-amber-300"));
      localChip.appendChild(el("span", "", tx("Bytter til Pi...", "Switching to Pi...")));
    } else {
      localChip.textContent = tx("Kun Pi", "Pi Only");
    }
    localChip.addEventListener("click", async () => {
      if (pendingRoomPresetId !== null) return;
      pendingRoomPresetId = 0;
      lastPresetsSignature = "";
      lastSpeakersSignature = "";
      renderRoomPresetsBar(latestPresetsCache, latestMultiroomActive);
      renderMultiroomSpeakers(latestSpeakersCache, latestMultiroomActive);
      setMultiroomProgress(
        "working",
        tx("Bytter til lokal avspilling på Pi...", "Switching to local playback on Pi..."),
        tx("Kobler fra eksterne AirPlay 2-høyttalere", "Disconnecting external AirPlay 2 speakers")
      );
      showProgressToast(tx("Bytter lyd tilbake til lokal Pi...", "Switching audio back to local Pi..."));
      try {
        const res = await apiRequest("/api/player/presets/apply", "POST", { preset_id: 0 });
        pendingRoomPresetId = null;
        lastPresetsSignature = "";
        lastSpeakersSignature = "";
        if (res.status) renderStatus(res.status);
        setMultiroomProgress("done", tx("Klar – spiller lokalt på Raspberry Pi", "Ready – playing locally on Raspberry Pi"), "");
        showToast(tx("Byttet til lokal avspilling på Pi.", "Switched to local playback on Pi."));
      } catch (err) {
        pendingRoomPresetId = null;
        lastPresetsSignature = "";
        lastSpeakersSignature = "";
        renderRoomPresetsBar(latestPresetsCache, latestMultiroomActive);
        renderMultiroomSpeakers(latestSpeakersCache, latestMultiroomActive);
        setMultiroomProgress("hidden");
        showToast(err.message, true);
      }
    });
    bar.appendChild(localChip);

    presets.forEach((pr) => {
      const isThisPending = pendingRoomPresetId === pr.id;
      const pill = el(
        "div",
        isThisPending
          ? "inline-flex items-center overflow-hidden rounded-xl border border-amber-400/70 bg-amber-500/20"
          : "inline-flex items-center overflow-hidden rounded-xl border border-white/10 bg-white/[0.05] transition hover:border-amber-400/50"
      );
      const applyBtn = el(
        "button",
        "inline-flex items-center gap-1.5 px-2.5 py-1 text-[11px] font-bold text-zinc-100 hover:text-amber-300"
      );
      applyBtn.type = "button";
      applyBtn.disabled = anyPresetBusy;
      if (isThisPending) {
        applyBtn.appendChild(createSpinnerSvg("h-3 w-3 animate-spin text-amber-300"));
        applyBtn.appendChild(el("span", "text-amber-200", tx(`Kobler «${pr.name}»...`, `Connecting "${pr.name}"...`)));
      } else {
        applyBtn.textContent = pr.name;
      }
      applyBtn.addEventListener("click", async () => {
        if (pendingRoomPresetId !== null) return;
        pendingRoomPresetId = pr.id;
        lastPresetsSignature = "";
        lastSpeakersSignature = "";
        renderRoomPresetsBar(latestPresetsCache, latestMultiroomActive);
        renderMultiroomSpeakers(latestSpeakersCache, latestMultiroomActive);
        setMultiroomProgress(
          "working",
          tx(`Aktiverer rom-scene «${pr.name}»...`, `Activating room scene "${pr.name}"...`),
          tx("Vekker AirPlay 2-høyttalere og synkroniserer lydstrøm (2–5 sek)", "Waking AirPlay 2 speakers and syncing audio stream (2–5s)")
        );
        showProgressToast(tx(`Aktiverer rom-scene «${pr.name}»...`, `Activating room scene "${pr.name}"...`));
        try {
          const res = await apiRequest("/api/player/presets/apply", "POST", { preset_id: pr.id });
          pendingRoomPresetId = null;
          lastPresetsSignature = "";
          lastSpeakersSignature = "";
          if (res.status) renderStatus(res.status);
          setMultiroomProgress("done", tx(`Rom-scene «${pr.name}» er aktiv!`, `Room scene "${pr.name}" is active!`), "");
          showToast(tx(`Aktiverte rom-scene «${pr.name}»`, `Activated room scene "${pr.name}"`));
        } catch (err) {
          pendingRoomPresetId = null;
          lastPresetsSignature = "";
          lastSpeakersSignature = "";
          renderRoomPresetsBar(latestPresetsCache, latestMultiroomActive);
          renderMultiroomSpeakers(latestSpeakersCache, latestMultiroomActive);
          setMultiroomProgress("hidden");
          showToast(err.message, true);
        }
      });

      const delBtn = el(
        "button",
        "border-l border-white/10 px-1.5 py-1 text-[11px] text-zinc-400 hover:bg-rose-500/20 hover:text-rose-300",
        "×"
      );
      delBtn.type = "button";
      delBtn.disabled = anyPresetBusy;
      delBtn.title = tx(`Slett scenen ${pr.name}`, `Delete scene ${pr.name}`);
      delBtn.addEventListener("click", async () => {
        try {
          await apiRequest(`/api/player/presets/${pr.id}`, "DELETE");
          lastPresetsSignature = "";
          await refreshPlayerStatus(true);
          showToast(tx(`Slettet rom-scene «${pr.name}»`, `Deleted room scene "${pr.name}"`));
        } catch (err) {
          showToast(err.message, true);
        }
      });

      pill.appendChild(applyBtn);
      pill.appendChild(delBtn);
      bar.appendChild(pill);
    });
  }

  function renderMultiroomSpeakers(speakers, multiroomActive) {
    const badge = document.getElementById("multiroom-count-badge");
    const wrap = document.getElementById("airplay-speakers-list");
    if (!wrap) return;

    latestSpeakersCache = speakers;
    latestMultiroomActive = multiroomActive;

    const isBusy = pendingSpeakerOps.size > 0 || pendingRoomPresetId !== null;
    const selectedRemote = speakers.filter((s) => s.selected && (s.type === "AirPlay 2" || s.type === "Bluetooth")).length;
    if (badge) {
      clearChildren(badge);
      if (isBusy) {
        const bRow = el("span", "inline-flex items-center gap-1.5");
        bRow.appendChild(createSpinnerSvg("h-3 w-3 animate-spin text-amber-300"));
        bRow.appendChild(el("span", "", tx("Jobber...", "Working...")));
        badge.appendChild(bRow);
        badge.className = "rounded-full border border-amber-400/60 bg-amber-500/20 px-2.5 py-0.5 text-[11px] font-extrabold text-amber-200";
      } else if (selectedRemote > 0) {
        badge.textContent = tx(`${selectedRemote} aktiv`, `${selectedRemote} active`);
        badge.className = "rounded-full border border-emerald-400/50 bg-emerald-500/20 px-2.5 py-0.5 text-[11px] font-extrabold text-emerald-300";
      } else {
        badge.textContent = multiroomActive ? tx("Multi-rom", "Multi-room") : tx("Lokal utgang", "Local output");
        badge.className = "rounded-full border border-white/10 bg-white/[0.05] px-2.5 py-0.5 text-[11px] font-bold text-zinc-300";
      }
    }
    updateBottomSpeakersButton();

    if (Date.now() < speakerSliderBusyUntil && !isBusy) return;
    const pendingArr = Array.from(pendingSpeakerOps.entries());
    const lang = window.MidioI18n ? window.MidioI18n.getLang() : "nb";
    const sig = JSON.stringify({ speakers, pendingArr, pendingRoomPresetId, lang });
    if (sig === lastSpeakersSignature) return;
    lastSpeakersSignature = sig;

    clearChildren(wrap);
    if (!speakers.length) {
      wrap.appendChild(
        el(
          "p",
          "text-xs text-zinc-500",
          tx(
            "Ingen eksterne AirPlay 2- eller Bluetooth-høyttalere funnet ennå.",
            "No external AirPlay 2 or Bluetooth speakers added yet."
          )
        )
      );
      return;
    }

    const airplayRooms = speakers.filter((s) => s.type === "AirPlay 2");

    speakers.forEach((sp) => {
      const isBt = sp.type === "Bluetooth";
      const isHdmi = sp.type === "HDMI TV";
      const pendingAction = pendingSpeakerOps.get(sp.id) || "";
      const isRowBusy = Boolean(pendingAction);
      const displayName = trB(sp.name);
      const displayType =
        sp.type === "Lokal" || sp.type === "Lokal Pi"
          ? tx("Lokal Pi", "Local Pi")
          : isHdmi
            ? tx("HDMI TV-lyd", "HDMI TV Audio")
            : sp.type;

      // Finn eventuelle Bluetooth-høyttalere knyttet til dette AirPlay-rommet
      const linkedBtForThisRoom = !isBt && !isHdmi
        ? speakers.filter(
            (b) =>
              b.type === "Bluetooth" &&
              ((b.linked_room_id && b.linked_room_id === sp.id) ||
                (b.linked_room_name && b.linked_room_name.toLowerCase() === String(sp.name || "").toLowerCase()))
          )
        : [];

      const card = el(
        "div",
        isRowBusy
          ? "rounded-2xl border border-amber-400/70 bg-amber-500/15 px-3.5 py-2.5 shadow-[0_0_20px_rgba(245,158,11,0.14)] transition"
          : sp.selected
            ? isHdmi
              ? "rounded-2xl border border-emerald-400/50 bg-gradient-to-r from-emerald-500/15 via-emerald-500/[0.05] to-white/[0.02] px-3.5 py-2.5 transition"
              : isBt
                ? "rounded-2xl border border-sky-400/50 bg-gradient-to-r from-sky-500/15 via-sky-500/[0.05] to-white/[0.02] px-3.5 py-2.5 transition"
                : "rounded-2xl border border-amber-400/45 bg-gradient-to-r from-amber-500/15 via-amber-500/[0.05] to-white/[0.02] px-3.5 py-2.5 transition"
            : "rounded-2xl border border-white/[0.06] bg-white/[0.025] px-3.5 py-2 transition hover:border-white/15 hover:bg-white/[0.05]"
      );

      const topRow = el("div", "flex items-center justify-between gap-2.5");
      const toggleBtn = el("button", "flex min-w-0 flex-1 items-center gap-3 text-left focus:outline-none");
      toggleBtn.type = "button";
      toggleBtn.disabled = isRowBusy || pendingRoomPresetId !== null;

      let indicatorNode;
      if (isRowBusy) {
        indicatorNode = el(
          "span",
          "inline-flex h-5 w-9 shrink-0 items-center justify-center rounded-full border border-amber-400/50 bg-amber-500/20"
        );
        indicatorNode.appendChild(createSpinnerSvg("h-3.5 w-3.5 animate-spin text-amber-300"));
      } else {
        const switchTrack = el(
          "span",
          sp.selected
            ? isHdmi
              ? "relative inline-flex h-5 w-9 shrink-0 items-center rounded-full bg-gradient-to-r from-emerald-400 to-emerald-500 p-0.5 transition"
              : isBt
                ? "relative inline-flex h-5 w-9 shrink-0 items-center rounded-full bg-gradient-to-r from-sky-400 to-emerald-400 p-0.5 transition"
                : "relative inline-flex h-5 w-9 shrink-0 items-center rounded-full bg-gradient-to-r from-amber-400 to-amber-500 p-0.5 transition"
            : "relative inline-flex h-5 w-9 shrink-0 items-center rounded-full bg-zinc-800 p-0.5 ring-1 ring-white/10 transition"
        );
        const switchKnob = el(
          "span",
          sp.selected
            ? "h-4 w-4 translate-x-4 rounded-full bg-zinc-950 shadow transition"
            : "h-4 w-4 translate-x-0 rounded-full bg-zinc-400 transition"
        );
        switchTrack.appendChild(switchKnob);
        indicatorNode = switchTrack;
      }

      const nameWrap = el("div", "min-w-0 flex-1");
      nameWrap.appendChild(el("p", "truncate text-xs font-bold text-white", displayName));

      let subText = sp.selected ? `${displayType} • ${tx("Aktiv", "Active")}` : displayType;
      if (isBt && !sp.selected) {
        subText = sp.connected ? `Bluetooth • ${tx("Tilkoblet", "Connected")}` : `Bluetooth • ${tx("Hvilemodus", "Standby")}`;
      } else if (isHdmi && !sp.selected) {
        subText = sp.connected
          ? `${displayType} • ${tx("Klar", "Ready")}`
          : `${displayType} • ${tx("Ikke tilkoblet", "Disconnected")}`;
      }
      if (isBt && sp.linked_room_name) {
        subText += ` • ${tx("Rom", "Room")}: ${trB(sp.linked_room_name)}`;
      } else if (!isBt && !isHdmi && linkedBtForThisRoom.length > 0) {
        const btNames = linkedBtForThisRoom.map((b) => trB(b.name)).join(", ");
        subText += ` + BT (${btNames})`;
      }

      let subClass = sp.selected
        ? isHdmi
          ? "truncate text-[10px] font-semibold text-emerald-300"
          : isBt
            ? "truncate text-[10px] font-semibold text-sky-300"
            : "truncate text-[10px] font-semibold text-amber-300"
        : "truncate text-[10px] text-zinc-400";
      if (pendingAction === "connecting") {
        subText = isHdmi
          ? tx("Sender lyd til TV over HDMI...", "Routing audio to TV over HDMI...")
          : isBt
            ? tx("Vekker Bluetooth-høyttaler og kobler til lyd...", "Waking Bluetooth speaker and routing audio...")
            : linkedBtForThisRoom.length > 0
              ? tx("Kobler til AirPlay 2 + tilknyttet Bluetooth...", "Connecting AirPlay 2 + linked Bluetooth...")
              : tx("Kobler til AirPlay 2 og synkroniserer lyd...", "Connecting to AirPlay 2 and syncing audio...");
        subClass = "truncate text-[10px] font-extrabold text-amber-200 animate-pulse";
      } else if (pendingAction === "disconnecting") {
        subText = tx("Kobler fra høyttaler...", "Disconnecting speaker...");
        subClass = "truncate text-[10px] font-extrabold text-amber-200 animate-pulse";
      }
      nameWrap.appendChild(el("p", subClass, subText));

      toggleBtn.appendChild(indicatorNode);
      toggleBtn.appendChild(nameWrap);
      toggleBtn.addEventListener("click", async () => {
        if (pendingSpeakerOps.has(sp.id) || pendingRoomPresetId !== null) return;
        const targetSelected = !sp.selected;
        pendingSpeakerOps.set(sp.id, targetSelected ? "connecting" : "disconnecting");
        lastSpeakersSignature = "";
        renderMultiroomSpeakers(latestSpeakersCache, latestMultiroomActive);

        if (targetSelected) {
          setMultiroomProgress(
            "working",
            tx(`Kobler til «${displayName}»...`, `Connecting to "${displayName}"...`),
            isHdmi
              ? tx("Aktiverer direkte HDMI-lydutgang til TV via PipeWire", "Activating direct HDMI TV audio output via PipeWire")
              : isBt
                ? tx("Forhandler Bluetooth A2DP-tilkobling via PipeWire", "Negotiating Bluetooth A2DP connection via PipeWire")
                : linkedBtForThisRoom.length > 0
                  ? tx("Starter både AirPlay 2 og tilknyttet Bluetooth-høyttaler", "Starting both AirPlay 2 and linked Bluetooth speaker")
                  : tx("AirPlay 2 forhandler tilkobling og synkroniserer lydbuffer (2–5 sek)", "AirPlay 2 is negotiating connection and syncing audio buffer (2–5s)")
          );
          showProgressToast(tx(`Kobler til «${displayName}»...`, `Connecting to "${displayName}"...`));
        } else {
          setMultiroomProgress(
            "working",
            tx(`Kobler fra «${displayName}»...`, `Disconnecting "${displayName}"...`),
            tx("Oppdaterer aktiv lydruting", "Updating active audio routing")
          );
          showProgressToast(tx(`Kobler fra «${displayName}»...`, `Disconnecting "${displayName}"...`));
        }

        try {
          const res = await apiRequest("/api/player/speakers", "POST", {
            speaker_id: sp.id,
            selected: targetSelected,
          });
          pendingSpeakerOps.delete(sp.id);
          lastSpeakersSignature = "";
          if (res.status) renderStatus(res.status);
          if (pendingSpeakerOps.size === 0) {
            setMultiroomProgress(
              "done",
              targetSelected
                ? tx(`Tilkoblet «${displayName}»!`, `Connected to "${displayName}"!`)
                : tx(`Koblet fra «${displayName}»`, `Disconnected "${displayName}"`),
              ""
            );
          }
          showToast(
            targetSelected
              ? tx(`Koblet til «${displayName}»`, `Connected to "${displayName}"`)
              : tx(`Koblet fra «${displayName}»`, `Disconnected "${displayName}"`)
          );
        } catch (err) {
          pendingSpeakerOps.delete(sp.id);
          lastSpeakersSignature = "";
          renderMultiroomSpeakers(latestSpeakersCache, latestMultiroomActive);
          if (pendingSpeakerOps.size === 0) setMultiroomProgress("hidden");
          showToast(err.message, true);
        }
      });

      topRow.appendChild(toggleBtn);

      const rightBox = el("div", "flex shrink-0 items-center gap-1.5");
      let volLabelNode = null;

      if (isRowBusy) {
        rightBox.appendChild(
          el(
            "span",
            "rounded-md border border-amber-400/40 bg-amber-500/20 px-2 py-0.5 text-[10px] font-extrabold text-amber-200",
            pendingAction === "connecting" ? tx("Kobler...", "Linking...") : tx("Stopper...", "Stopping...")
          )
        );
      } else if (sp.requires_auth) {
        const pinBtn = el(
          "button",
          "rounded-lg border border-amber-400/50 bg-amber-500/15 px-2.5 py-0.5 text-[10px] font-extrabold text-amber-300",
          "PIN"
        );
        pinBtn.type = "button";
        pinBtn.addEventListener("click", async () => {
          const pin = window.prompt(
            tx(`Skriv inn 4-sifret AirPlay-kode som vises på ${displayName}:`, `Enter the 4-digit AirPlay code displayed on ${displayName}:`)
          );
          if (!pin) return;
          showProgressToast(tx(`Parer med «${displayName}»...`, `Pairing with "${displayName}"...`));
          try {
            await apiRequest("/api/admin/speakers/pin", "POST", { speaker_id: sp.id, pin: pin.trim() });
            lastSpeakersSignature = "";
            await refreshPlayerStatus(true);
            showToast(tx(`Paret med ${displayName}!`, `Paired with ${displayName}!`));
          } catch (err) {
            showToast(err.message, true);
          }
        });
        rightBox.appendChild(pinBtn);
      } else {
        volLabelNode = el(
          "span",
          sp.selected
            ? isBt
              ? "font-mono text-[11px] font-extrabold text-sky-300"
              : "font-mono text-[11px] font-extrabold text-amber-300"
            : "font-mono text-[11px] text-zinc-500",
          `${sp.volume}%`
        );
        rightBox.appendChild(volLabelNode);
      }

      if (isBt && !isRowBusy) {
        const forgetBtn = el(
          "button",
          "rounded-lg border border-white/10 bg-white/[0.04] px-1.5 py-0.5 text-xs font-bold text-zinc-400 transition hover:border-rose-400/50 hover:bg-rose-500/20 hover:text-rose-200",
          "×"
        );
        forgetBtn.type = "button";
        forgetBtn.title = tx(`Glem Bluetooth-høyttaleren ${displayName}`, `Forget Bluetooth speaker ${displayName}`);
        forgetBtn.addEventListener("click", async () => {
          if (
            !window.confirm(
              tx(
                `Vil du koble fra og glemme Bluetooth-høyttaleren «${displayName}»?`,
                `Disconnect and forget Bluetooth speaker "${displayName}"?`
              )
            )
          ) {
            return;
          }
          try {
            const res = await apiRequest(`/api/player/bluetooth/${encodeURIComponent(sp.id)}`, "DELETE");
            lastSpeakersSignature = "";
            if (res.status) renderStatus(res.status);
            showToast(tx(`Fjernet Bluetooth-høyttaleren «${displayName}».`, `Removed Bluetooth speaker "${displayName}".`));
          } catch (err) {
            showToast(err.message, true);
          }
        });
        rightBox.appendChild(forgetBtn);
      }

      topRow.appendChild(rightBox);
      card.appendChild(topRow);

      if (sp.selected && !isRowBusy) {
        const volRow = el("div", "mt-2.5 flex items-center gap-2 pl-1");
        const slider = document.createElement("input");
        slider.type = "range";
        slider.min = "0";
        slider.max = "100";
        slider.value = String(sp.volume);
        slider.className = "hifi-range w-full";
        let spDebounce = null;
        slider.addEventListener("input", () => {
          speakerSliderBusyUntil = Date.now() + 1800;
          const v = Number(slider.value);
          if (volLabelNode) volLabelNode.textContent = `${v}%`;
          if (spDebounce) clearTimeout(spDebounce);
          spDebounce = setTimeout(async () => {
            try {
              await apiRequest("/api/player/speakers", "POST", {
                speaker_id: sp.id,
                volume: v,
              });
            } catch (err) {
              showToast(err.message, true);
            }
          }, 160);
        });
        volRow.appendChild(slider);
        card.appendChild(volRow);
      }

      // Rom-kobling for Bluetooth-høyttalere: knytt høyttaleren til et valgfritt AirPlay-rom!
      if (isBt && airplayRooms.length > 0 && !isRowBusy) {
        const linkRow = el("div", "mt-2 flex items-center justify-between gap-2 border-t border-white/[0.06] pt-2");
        linkRow.appendChild(
          el("span", "shrink-0 text-[10px] font-bold uppercase tracking-wider text-zinc-400", tx("Knytt til rom:", "Link to room:"))
        );
        const sel = document.createElement("select");
        sel.className =
          "min-w-0 flex-1 rounded-lg border border-white/10 bg-zinc-900/90 px-2 py-1 text-[11px] font-semibold text-zinc-200 focus:border-sky-400 focus:outline-none";
        const noneOpt = document.createElement("option");
        noneOpt.value = "";
        noneOpt.textContent = tx("Frittstående (velges separat)", "Standalone (toggle separately)");
        sel.appendChild(noneOpt);

        airplayRooms.forEach((rm) => {
          const opt = document.createElement("option");
          opt.value = rm.id;
          opt.dataset.roomName = rm.name;
          opt.textContent = trB(rm.name);
          if (
            (sp.linked_room_id && sp.linked_room_id === rm.id) ||
            (!sp.linked_room_id && sp.linked_room_name && sp.linked_room_name.toLowerCase() === String(rm.name || "").toLowerCase())
          ) {
            opt.selected = true;
          }
          sel.appendChild(opt);
        });

        sel.addEventListener("change", async () => {
          const chosenId = sel.value;
          const chosenOpt = sel.options[sel.selectedIndex];
          const chosenName = chosenId && chosenOpt ? chosenOpt.dataset.roomName || chosenOpt.textContent || "" : "";
          try {
            const res = await apiRequest("/api/player/speakers", "POST", {
              speaker_id: sp.id,
              linked_room_id: chosenId,
              linked_room_name: chosenName,
            });
            lastSpeakersSignature = "";
            if (res.status) renderStatus(res.status);
            showToast(
              chosenId
                ? tx(
                    `Knyttet «${displayName}» til rommet «${trB(chosenName)}»!`,
                    `Linked "${displayName}" to room "${trB(chosenName)}"!`
                  )
                : tx(`«${displayName}» er nå frittstående.`, `"${displayName}" is now standalone.`)
            );
          } catch (err) {
            showToast(err.message, true);
          }
        });
        linkRow.appendChild(sel);
        card.appendChild(linkRow);
      }

      wrap.appendChild(card);
    });
  }

  async function scanAndRenderBluetoothSpeakers() {
    const scanBtn = document.getElementById("btn-scan-bt-speakers");
    const box = document.getElementById("bt-scan-results-box");
    const list = document.getElementById("bt-scan-results-list");
    if (!scanBtn || !box || !list) return;

    scanBtn.disabled = true;
    clearChildren(scanBtn);
    scanBtn.appendChild(createSpinnerSvg("h-3.5 w-3.5 shrink-0 animate-spin text-sky-300"));
    scanBtn.appendChild(el("span", "", tx("Søker etter Bluetooth-høyttalere (7 sek)...", "Scanning for Bluetooth speakers (7s)...")));

    box.classList.remove("hidden");
    clearChildren(list);
    list.appendChild(
      el("p", "py-1.5 text-xs text-sky-200", tx("Leter etter høyttalere i paringsmodus...", "Looking for speakers in pairing mode..."))
    );

    const restoreScanBtn = () => {
      scanBtn.disabled = false;
      clearChildren(scanBtn);
      const lbl = el("span", "", tx("+ Søk etter Bluetooth-høyttaler på nytt", "+ Scan for Bluetooth speakers again"));
      lbl.id = "bt-scan-btn-label";
      scanBtn.appendChild(lbl);
    };

    try {
      const res = await apiRequest("/api/player/bluetooth/scan", "POST", {});
      restoreScanBtn();
      clearChildren(list);
      const discovered = Array.isArray(res.discovered) ? res.discovered : [];
      if (!discovered.length) {
        list.appendChild(
          el(
            "p",
            "py-1.5 text-xs text-zinc-400",
            tx(
              "Fant ingen nye Bluetooth-høyttalere. Hold inne Bluetooth-knappen på høyttaleren til den blinker, og søk på nytt.",
              "No Bluetooth speakers found. Hold the pairing button on your speaker until it flashes, then scan again."
            )
          )
        );
        return;
      }

      const airplayRooms = Array.isArray(latestSpeakersCache)
        ? latestSpeakersCache.filter((s) => s.type === "AirPlay 2")
        : [];

      discovered.forEach((dev) => {
        const row = el(
          "div",
          "flex flex-col gap-2 rounded-xl border border-white/10 bg-white/[0.04] p-2.5"
        );
        const top = el("div", "flex items-center justify-between gap-2");
        const info = el("div", "min-w-0 flex-1");
        info.appendChild(el("p", "truncate text-xs font-extrabold text-white", dev.name || dev.mac));
        info.appendChild(
          el(
            "p",
            "truncate font-mono text-[10px] text-zinc-400",
            `${dev.mac}${dev.is_audio_sink ? " • A2DP Audio" : ""}`
          )
        );

        let roomSelect = null;
        if (airplayRooms.length > 0 && !dev.already_added) {
          roomSelect = document.createElement("select");
          roomSelect.className =
            "w-full rounded-lg border border-white/10 bg-zinc-900 px-2 py-1 text-[11px] font-semibold text-zinc-200 focus:border-sky-400 focus:outline-none";
          const standaloneOpt = document.createElement("option");
          standaloneOpt.value = "";
          standaloneOpt.textContent = tx("Rom: Frittstående (kan endres når som helst)", "Room: Standalone (can be changed anytime)");
          roomSelect.appendChild(standaloneOpt);
          airplayRooms.forEach((rm) => {
            const opt = document.createElement("option");
            opt.value = rm.id;
            opt.dataset.roomName = rm.name;
            opt.textContent = `${tx("Knytt til rom", "Link to room")}: ${trB(rm.name)}`;
            roomSelect.appendChild(opt);
          });
        }

        const pairBtn = el(
          "button",
          dev.already_added
            ? "shrink-0 rounded-lg border border-emerald-400/40 bg-emerald-500/15 px-2.5 py-1 text-[11px] font-extrabold text-emerald-300"
            : "shrink-0 rounded-lg bg-sky-400 px-3 py-1 text-[11px] font-extrabold text-zinc-950 shadow hover:bg-sky-300",
          dev.already_added ? tx("Lagt til", "Added") : tx("Koble til", "Connect")
        );
        pairBtn.type = "button";
        pairBtn.disabled = Boolean(dev.already_added);
        pairBtn.addEventListener("click", async () => {
          pairBtn.disabled = true;
          clearChildren(pairBtn);
          pairBtn.appendChild(createSpinnerSvg("h-3 w-3 animate-spin text-zinc-950"));
          const chosenId = roomSelect ? roomSelect.value : "";
          const chosenOpt = roomSelect && roomSelect.selectedIndex >= 0 ? roomSelect.options[roomSelect.selectedIndex] : null;
          const chosenName = chosenId && chosenOpt ? chosenOpt.dataset.roomName || "" : "";

          setMultiroomProgress(
            "working",
            tx(`Parer og kobler til «${dev.name}»...`, `Pairing and connecting "${dev.name}"...`),
            tx("Setter opp Bluetooth A2DP-lydutgang i PipeWire", "Configuring Bluetooth A2DP audio sink in PipeWire")
          );
          showProgressToast(tx(`Parer med «${dev.name}»...`, `Pairing with "${dev.name}"...`));
          try {
            const pairRes = await apiRequest("/api/player/bluetooth/pair", "POST", {
              mac: dev.mac,
              name: dev.name,
              linked_room_id: chosenId,
              linked_room_name: chosenName,
            });
            lastSpeakersSignature = "";
            if (pairRes.status) renderStatus(pairRes.status);
            pairBtn.className =
              "shrink-0 rounded-lg border border-emerald-400/40 bg-emerald-500/15 px-2.5 py-1 text-[11px] font-extrabold text-emerald-300";
            pairBtn.textContent = tx("Tilkoblet!", "Connected!");
            if (roomSelect) roomSelect.classList.add("hidden");
            setMultiroomProgress(
              "done",
              tx(`Bluetooth-høyttaler «${pairRes.speaker_name || dev.name}» er klar!`, `Bluetooth speaker "${pairRes.speaker_name || dev.name}" is ready!`),
              ""
            );
            showToast(
              chosenName
                ? tx(
                    `Koblet til «${pairRes.speaker_name || dev.name}» og knyttet den til «${trB(chosenName)}»!`,
                    `Connected "${pairRes.speaker_name || dev.name}" and linked it to "${trB(chosenName)}"!`
                  )
                : tx(`Koblet til Bluetooth-høyttaleren «${pairRes.speaker_name || dev.name}»!`, `Connected Bluetooth speaker "${pairRes.speaker_name || dev.name}"!`)
            );
          } catch (err) {
            pairBtn.disabled = false;
            pairBtn.textContent = tx("Koble til", "Connect");
            setMultiroomProgress("hidden");
            showToast(err.message, true);
          }
        });

        top.appendChild(info);
        top.appendChild(pairBtn);
        row.appendChild(top);
        if (roomSelect) row.appendChild(roomSelect);
        list.appendChild(row);
      });
    } catch (err) {
      restoreScanBtn();
      clearChildren(list);
      list.appendChild(el("p", "py-1 text-xs text-rose-400", trB(err.message)));
      showToast(err.message, true);
    }
  }

  // --- Sanntids Server-Sent Events (SSE) med automatisk polling-reserve og «På farten» offline-deteksjon ---
  function handleIncomingServerStatus(srvStatus) {
    if (!srvStatus) return;
    consecutiveStatusFailures = 0;
    if (abState.offlineOnTheGo) {
      setOfflineOnTheGo(false);
    } else if (!didInitialOfflineSync && window.MidioOfflineAb) {
      didInitialOfflineSync = true;
      window.MidioOfflineAb.syncPendingWithServer(abState.profileSlug).then((res) => {
        if (res && res.synced > 0) loadAudiobooksOverview(false);
      });
    }
    if (srvStatus.ui_build_id && window.MidioI18n?.checkBuildId) {
      if (window.MidioI18n.checkBuildId(srvStatus.ui_build_id)) return;
    }
    const prevHomePlaying = Boolean(lastHomeServerStatus?.playing && (lastHomeServerStatus?.source || "idle") !== "idle");
    const nextHomePlaying = Boolean(srvStatus.playing && (srvStatus.source || "idle") !== "idle");
    lastHomeServerStatus = srvStatus;

    if (window.MidioOfflineAb?.isActive()) {
      // Hvis enheten kun står på lokal pause og noen starter avspilling på hjemmeanlegget, la hjemmeanlegget ta over
      if (!window.MidioOfflineAb.isPlaying() && !prevHomePlaying && nextHomePlaying) {
        window.MidioOfflineAb.stopLocal().then(() => renderStatus(srvStatus));
        return;
      }
      // Ellers lar vi den aktive lokale hodetelefon-/enhetsspilleren eie spiller-UI-et
      return;
    }
    renderStatus(srvStatus);
  }

  function connectRealtimeSSE() {
    if (typeof EventSource === "undefined" || abState.offlineOnTheGo) return;
    if (typeof navigator.onLine === "boolean" && !navigator.onLine) {
      setOfflineOnTheGo(true);
      return;
    }
    if (sseSource) {
      try {
        sseSource.close();
      } catch (_e) {
        // Stille
      }
      sseSource = null;
    }
    try {
      sseSource = new EventSource("/api/player/events");
      sseSource.onopen = () => {
        sseHealthy = true;
        if (abState.offlineOnTheGo) setOfflineOnTheGo(false);
      };
      sseSource.onmessage = (ev) => {
        sseHealthy = true;
        try {
          const parsed = JSON.parse(ev.data);
          if (parsed && parsed.status) {
            handleIncomingServerStatus(parsed.status);
          }
        } catch (_e) {
          // Ignorer ufullstendig linje
        }
      };
      sseSource.onerror = () => {
        sseHealthy = false;
      };
    } catch (_err) {
      sseHealthy = false;
    }
  }

  async function refreshPlayerStatus(force = false) {
    if (typeof navigator.onLine === "boolean" && !navigator.onLine) {
      setOfflineOnTheGo(true);
      return;
    }
    if (!force && (document.hidden || sseHealthy)) return;
    try {
      const data = await apiRequest("/api/player/status");
      if (data && data.status) {
        handleIncomingServerStatus(data.status);
      }
    } catch (err) {
      if (err && err.status === 200 && err.serverData && err.serverData.status) {
        consecutiveStatusFailures = 0;
        if (abState.offlineOnTheGo) setOfflineOnTheGo(false);
        renderStatus(err.serverData.status);
        return;
      }
      consecutiveStatusFailures += 1;
      if (consecutiveStatusFailures >= 2 || (force && !lastHomeServerStatus)) {
        setOfflineOnTheGo(true);
      }
    }
  }

  // --- Avspillingshandlinger & Direkte Favoritt-stjernemerking ---
  async function playStation(slug) {
    try {
      const data = await apiRequest("/api/player/play", "POST", { slug });
      renderStatus(data.status);
      showToast(tx("Starter direkteradio...", "Starting live radio..."));
    } catch (err) {
      showToast(err.message, true);
    }
  }

  function createEqIndicatorNode(slug, isPlayingNow) {
    const wrap = el(
      "span",
      isPlayingNow ? "eq-playing flex h-4 items-end gap-0.5 px-1" : "eq-playing hidden h-4 items-end gap-0.5 px-1"
    );
    wrap.setAttribute("data-playing-dot", slug);
    wrap.appendChild(el("span", "eq-bar eq-bar-1 h-3.5 w-1 rounded-full bg-amber-400"));
    wrap.appendChild(el("span", "eq-bar eq-bar-2 h-4 w-1 rounded-full bg-emerald-400"));
    wrap.appendChild(el("span", "eq-bar eq-bar-3 h-3 w-1 rounded-full bg-amber-400"));
    return wrap;
  }

  function renderFavoritesGrid(favorites) {
    const grid = document.getElementById("favorites-grid");
    if (!grid) return;
    clearChildren(grid);

    if (!favorites || !favorites.length) {
      const emptyEl = el(
        "p",
        "glass-card col-span-full rounded-2xl p-4 text-sm text-zinc-400",
        tx(
          "Ingen favoritter valgt akkurat nå. Klikk på ☆ ved en kanal i listen under for å feste den her.",
          "No favorites pinned right now. Click ☆ next to any station in the list below to pin it here."
        )
      );
      emptyEl.setAttribute("data-i18n", "fav_empty");
      grid.appendChild(emptyEl);
      return;
    }

    favorites.forEach((st) => {
      const isPlayingNow = Boolean(currentPlayingSlug && currentPlayingSlug === st.slug);
      const card = el(
        "div",
        `station-card glass-card group relative flex items-center gap-2.5 rounded-2xl p-3.5 transition-all duration-200 hover:-translate-y-0.5${isPlayingNow ? " station-active-ring" : ""}`
      );
      card.setAttribute("data-station-card", st.slug);

      const playBtn = el("button", "flex min-w-0 flex-1 items-center gap-3.5 text-left focus:outline-none");
      playBtn.type = "button";
      playBtn.setAttribute("data-action", "play-station");
      playBtn.setAttribute("data-slug", st.slug);

      const imgWrap = el("div", "relative shrink-0");
      const img = document.createElement("img");
      img.src = `/logos/${encodeURIComponent(st.logo_filename)}?v=2`;
      img.alt = st.name;
      img.loading = "lazy";
      img.className = "h-14 w-14 rounded-2xl bg-zinc-950 object-cover shadow-lg ring-1 ring-white/10 transition duration-200 group-hover:scale-[1.03]";
      imgWrap.appendChild(img);

      const info = el("div", "min-w-0 flex-1");
      info.appendChild(
        el(
          "span",
          "block truncate text-sm font-extrabold tracking-tight text-zinc-50 transition group-hover:text-amber-300 sm:text-[15px]",
          st.name
        )
      );
      const meta = el("div", "mt-1 flex items-center gap-1.5 text-[11px] text-zinc-400");
      meta.appendChild(el("span", "truncate", st.region || tx("Norge", "Norway")));
      meta.appendChild(el("span", "text-zinc-600", "•"));
      meta.appendChild(el("span", "shrink-0 font-mono text-[10px] text-zinc-400", st.codec || "AAC"));
      info.appendChild(meta);

      playBtn.appendChild(imgWrap);
      playBtn.appendChild(info);
      playBtn.appendChild(createEqIndicatorNode(st.slug, isPlayingNow));

      const starBtn = el(
        "button",
        "fav-star-btn flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border border-amber-400/35 bg-amber-500/15 text-base text-amber-300 transition hover:border-amber-300 hover:bg-amber-500/25 focus:outline-none focus:ring-2 focus:ring-amber-500",
        "★"
      );
      starBtn.type = "button";
      starBtn.setAttribute("data-action", "toggle-favorite");
      starBtn.setAttribute("data-slug", st.slug);
      starBtn.setAttribute("data-fav-state", "1");
      starBtn.setAttribute("data-i18n-title", "fav_remove_title");
      starBtn.title = tx(
        "Fjern fra Husets favoritter (kanalen beholdes i katalogen)",
        "Remove from Household Favorites (keeps station in catalog)"
      );
      starBtn.setAttribute("aria-label", tx(`Fjern ${st.name} fra favoritter`, `Remove ${st.name} from favorites`));

      card.appendChild(playBtn);
      card.appendChild(starBtn);
      grid.appendChild(card);
    });

    renderSpatialFavoritesRow(favorites);
  }

  function renderSpatialFavoritesRow(favorites) {
    const row = document.getElementById("spatial-favorites-row");
    if (!row) return;
    clearChildren(row);
    if (!favorites || !favorites.length) {
      const emptyEl = el(
        "p",
        "glass-card col-span-full w-full rounded-3xl p-5 text-sm text-zinc-300",
        tx(
          "Ingen favoritter valgt akkurat nå. Klikk på ☆ ved en kanal i listen for å feste den her.",
          "No favorites pinned right now. Click ☆ next to any station to pin it here."
        )
      );
      emptyEl.setAttribute("data-i18n", "fav_empty");
      row.appendChild(emptyEl);
      return;
    }

    favorites.forEach((st) => {
      const isPlayingNow = Boolean(currentPlayingSlug && currentPlayingSlug === st.slug);
      const tile = el(
        "div",
        `station-card glass-card group rounded-2xl transition-all duration-200 hover:-translate-y-0.5${isPlayingNow ? " station-active-ring" : ""}`
      );
      tile.setAttribute("data-station-card", st.slug);
      tile.setAttribute("data-station-id", String(st.id || ""));
      tile.setAttribute("data-station-name", st.name || "");
      tile.setAttribute("data-category", st.category || "");
      tile.setAttribute("data-nrk-channel", st.nrk_channel_id || "");

      const btn = el(
        "button",
        "flex min-h-[4.25rem] w-full items-center gap-3 p-2.5 text-left active:scale-[0.98] focus:outline-none sm:p-3"
      );
      btn.type = "button";
      btn.setAttribute("data-action", "play-station");
      btn.setAttribute("data-slug", st.slug);

      const artBox = el(
        "div",
        "relative h-11 w-11 shrink-0 overflow-hidden rounded-xl border border-white/10 bg-zinc-950 shadow-md sm:h-12 sm:w-12"
      );
      const img = document.createElement("img");
      img.src = `/logos/${encodeURIComponent(st.logo_filename)}?v=2`;
      img.alt = st.name;
      img.loading = "lazy";
      img.className = "h-full w-full object-cover transition duration-500 group-hover:scale-105";
      artBox.appendChild(img);

      const textWrap = el("div", "min-w-0 flex-1");
      textWrap.appendChild(
        el(
          "span",
          "block truncate text-xs font-extrabold tracking-tight text-white transition group-hover:text-amber-200 sm:text-sm",
          st.name
        )
      );
      textWrap.appendChild(el("p", "nrk-card-program mt-0.5 hidden truncate text-[11px] font-bold text-amber-300"));
      textWrap.appendChild(
        el("p", "nrk-card-sub mt-0.5 truncate text-[11px] font-medium text-zinc-400", st.subtitle || st.region || "")
      );

      const rightWrap = el("div", "flex shrink-0 items-center gap-1.5");
      rightWrap.appendChild(createEqIndicatorNode(st.slug, isPlayingNow));
      const playCircle = el(
        "span",
        "hidden h-8 w-8 items-center justify-center rounded-full border border-white/10 bg-white/[0.06] text-zinc-300 transition group-hover:border-amber-400/40 group-hover:bg-amber-500/20 group-hover:text-amber-200 sm:flex"
      );
      const triSvg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      triSvg.setAttribute("viewBox", "0 0 24 24");
      triSvg.setAttribute("fill", "currentColor");
      triSvg.setAttribute("aria-hidden", "true");
      triSvg.setAttribute("class", "ml-0.5 h-3 w-3");
      const poly = document.createElementNS("http://www.w3.org/2000/svg", "polygon");
      poly.setAttribute("points", "6 4 20 12 6 20 6 4");
      triSvg.appendChild(poly);
      playCircle.appendChild(triSvg);
      rightWrap.appendChild(playCircle);

      btn.appendChild(artBox);
      btn.appendChild(textWrap);
      btn.appendChild(rightWrap);
      tile.appendChild(btn);
      row.appendChild(tile);
    });
  }

  function syncStationRowStars(slug, isFav) {
    document.querySelectorAll(`.station-row [data-action="toggle-favorite"][data-slug="${CSS.escape(slug)}"]`).forEach((btn) => {
      btn.setAttribute("data-fav-state", isFav ? "1" : "0");
      btn.textContent = isFav ? "★" : "☆";
      btn.setAttribute("data-i18n-title", isFav ? "fav_remove_title" : "fav_add_title");
      btn.title = isFav
        ? tx("Fjern fra Husets favoritter (kanalen beholdes i katalogen)", "Remove from Household Favorites (keeps station in catalog)")
        : tx("Legg til i Husets favoritter", "Add to Household Favorites");
      btn.className = isFav
        ? "fav-star-btn flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border border-amber-400/45 bg-amber-500/15 text-base text-amber-300 transition hover:bg-amber-500/25 focus:outline-none focus:ring-2 focus:ring-amber-500"
        : "fav-star-btn flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border border-white/10 bg-white/[0.03] text-base text-zinc-500 transition hover:border-amber-400/40 hover:text-amber-300 focus:outline-none focus:ring-2 focus:ring-amber-500";
    });
  }

  async function toggleStationFavorite(slug, explicitFav = null) {
    try {
      const payload = { slug };
      if (explicitFav !== null) payload.is_favorite = Boolean(explicitFav);
      const res = await apiRequest("/api/player/favorites/toggle", "POST", payload);
      if (res.station) {
        syncStationRowStars(res.station.slug, Boolean(res.station.is_favorite));
        showToast(
          res.station.is_favorite
            ? tx(`La til «${res.station.name}» i Husets favoritter`, `Added "${res.station.name}" to Household Favorites`)
            : tx(
                `Fjernet «${res.station.name}» fra Husets favoritter (fortsatt i kanallisten)`,
                `Removed "${res.station.name}" from Household Favorites (still in catalog)`
              )
        );
      }
      if (Array.isArray(res.favorites)) {
        renderFavoritesGrid(res.favorites);
      }
      return res;
    } catch (err) {
      showToast(err.message, true);
      return null;
    }
  }

  async function stopPlayback() {
    if (window.MidioOfflineAb?.isActive()) {
      await runWithPlaybackLoading(
        tx("Stopper...", "Stopping..."),
        "LOCAL_AB_STOP",
        () => window.MidioOfflineAb.stopLocal(),
        "stop"
      );
      if (!abState.offlineOnTheGo && lastHomeServerStatus) {
        renderStatus(lastHomeServerStatus);
      }
      showToast(tx("Lokal avspilling stoppet.", "Local playback stopped."));
      return;
    }
    if (abState.offlineOnTheGo) return;
    try {
      const data = await apiRequest("/api/player/stop", "POST", {});
      lastHomeServerStatus = data.status;
      renderStatus(data.status);
      showToast(tx("Avspilling stoppet.", "Playback stopped."));
    } catch (err) {
      showToast(err.message, true);
    }
  }

  async function togglePlayOrFirstFavorite() {
    if (window.MidioOfflineAb?.isActive()) {
      if (window.MidioOfflineAb.isPlaying()) {
        await runWithPlaybackLoading(
          tx("Pauser...", "Pausing..."),
          "LOCAL_AB_PAUSE",
          () => window.MidioOfflineAb.pauseLocal(),
          "stop"
        );
      } else {
        await runWithPlaybackLoading(
          tx("Fortsetter...", "Resuming..."),
          "LOCAL_AB_RESUME",
          () => window.MidioOfflineAb.resumeLocal(),
          "start"
        );
      }
      return;
    }
    if (abState.offlineOnTheGo) {
      if (abState.continueBooks.length > 0) {
        await playAudiobook(abState.continueBooks[0].book_uid);
      } else if (abState.books.length > 0) {
        await playAudiobook(abState.books[0].book_uid);
      }
      return;
    }
    const ssActiveNow = Boolean(lastKnownStatus?.atmosphere?.soundscape?.active);
    if (lastKnownStatus && ((lastKnownStatus.playing && (lastKnownStatus.source || "idle") !== "idle") || ssActiveNow)) {
      await stopPlayback();
      return;
    }
    const firstFav = document.querySelector("[data-action='play-station'][data-slug]");
    const slug = firstFav?.getAttribute("data-slug") || "";
    if (slug) {
      await playStation(slug);
    }
  }

  async function seekMedia(deltaSec) {
    if (window.MidioOfflineAb?.isActive()) {
      await window.MidioOfflineAb.seekRelativeLocal(deltaSec);
      return;
    }
    if (abState.offlineOnTheGo) return;
    try {
      const data = await apiRequest("/api/player/seek", "POST", { delta_sec: deltaSec });
      const audioEl = document.getElementById("browser-local-audio");
      if (browserAudioMode !== "off" && audioEl && !audioEl.paused) {
        try {
          audioEl.currentTime = Math.max(0, (audioEl.currentTime || 0) + Number(deltaSec));
        } catch (_e) {
          // Stille
        }
      }
      if (data.status) {
        lastHomeServerStatus = data.status;
        renderStatus(data.status);
      }
    } catch (err) {
      showToast(err.message, true);
    }
  }

  function syncFullscreenFavoriteBtn() {
    const fsFavBtn = document.getElementById("fs-fav-btn");
    const fsFavStar = document.getElementById("fs-fav-star");
    const fsFavLbl = document.getElementById("fs-fav-label");
    if (!fsFavBtn) return;
    if (!currentPlayingSlug || fsKioskActive) {
      fsFavBtn.className = "mt-3 hidden items-center gap-1.5 rounded-full border border-amber-400/35 bg-amber-500/10 px-3.5 py-1 text-xs font-extrabold text-amber-300";
      return;
    }
    fsFavBtn.classList.remove("hidden");
    fsFavBtn.classList.add("inline-flex");
    const rowStar = document.querySelector(`.station-row [data-action="toggle-favorite"][data-slug="${CSS.escape(currentPlayingSlug)}"]`);
    const isFav = rowStar ? rowStar.getAttribute("data-fav-state") === "1" : false;
    if (fsFavStar) fsFavStar.textContent = isFav ? "★" : "☆";
    if (fsFavLbl) fsFavLbl.textContent = isFav ? tx("I Husets favoritter", "In House Favorites") : tx("Legg til i favoritter", "Add to favorites");
    fsFavBtn.className = isFav
      ? "mt-3 inline-flex items-center gap-1.5 rounded-full border border-amber-400/50 bg-amber-500/20 px-3.5 py-1 text-xs font-extrabold text-amber-200 transition hover:bg-amber-500/30"
      : "mt-3 inline-flex items-center gap-1.5 rounded-full border border-white/15 bg-white/[0.06] px-3.5 py-1 text-xs font-bold text-zinc-300 transition hover:border-amber-400/45 hover:text-amber-200";
  }

  async function pushVolume(vol, muted = null) {
    const clamped = Math.max(0, Math.min(100, vol));
    currentVolume = clamped;
    const slider = document.getElementById("volume-slider");
    const mobSlider = document.getElementById("mobile-volume-slider");
    const fsSlider = document.getElementById("fs-volume-slider");
    const volVal = document.getElementById("volume-value");
    const mobVolVal = document.getElementById("mobile-volume-value");
    const fsVolVal = document.getElementById("fs-volume-value");
    const audioEl = document.getElementById("browser-local-audio");
    if (slider) slider.value = String(clamped);
    if (mobSlider) mobSlider.value = String(clamped);
    if (fsSlider) fsSlider.value = String(clamped);
    if (volVal) volVal.textContent = `${clamped} %`;
    if (mobVolVal) mobVolVal.textContent = `${clamped} %`;
    if (fsVolVal) fsVolVal.textContent = `${clamped} %`;
    if (audioEl) audioEl.volume = clamped / 100;
    if (window.MidioOfflineAb?.isActive()) {
      window.MidioOfflineAb.setLocalVolume(clamped, muted);
      return;
    }
    if (abState.offlineOnTheGo) return;

    const payload = { volume: clamped };
    if (muted !== null) {
      payload.muted = Boolean(muted);
    } else if (browserAudioMode === "only") {
      // Hold Pi-utgangen dempet mens brukeren justerer volumet i «Kun her»-modus
      payload.muted = true;
    }
    try {
      await apiRequest("/api/player/volume", "POST", payload);
    } catch (err) {
      showToast(err.message, true);
    }
  }

  // --- Hovedvisning: Lytt nå / Direkteradio / Podkaster / Lydbok / Kilder / TV ---
  function switchMainView(viewName) {
    if (!viewName) return;
    const prevView = activeMainView;
    activeMainView = viewName;
    document.querySelectorAll(".main-view-tab").forEach((tab) => {
      const v = tab.getAttribute("data-main-view");
      const active = v === viewName;
      if (tab.classList.contains("roon-nav-link")) {
        tab.classList.toggle("is-active", active);
        return;
      }
      tab.className = active
        ? "main-view-tab flex flex-1 flex-col items-center justify-center gap-0.5 rounded-full bg-white/15 px-2 py-1.5 text-[11px] font-extrabold text-white shadow transition sm:px-2.5"
        : "main-view-tab flex flex-1 flex-col items-center justify-center gap-0.5 rounded-full px-2 py-1.5 text-[11px] font-semibold text-zinc-400 transition hover:text-white sm:px-2.5";
    });
    document.getElementById("view-listen")?.classList.toggle("hidden", viewName !== "listen");
    document.getElementById("view-radio")?.classList.toggle("hidden", viewName !== "radio");
    document.getElementById("view-podcasts")?.classList.toggle("hidden", viewName !== "podcasts");
    document.getElementById("view-audiobooks")?.classList.toggle("hidden", viewName !== "audiobooks");
    document.getElementById("view-library")?.classList.toggle("hidden", viewName !== "library");
    document.getElementById("view-tv")?.classList.toggle("hidden", viewName !== "tv");

    if (lastKnownStatus && (prevView === "listen") !== (viewName === "listen")) {
      renderStatus(lastKnownStatus);
    }

    if (prevView !== viewName && typeof window.scrollTo === "function") {
      try {
        window.scrollTo({ top: 0, behavior: "instant" });
      } catch (_e) {
        window.scrollTo(0, 0);
      }
    }

    if (viewName === "podcasts") {
      loadPodcastsOverview();
    } else if (viewName === "audiobooks") {
      loadAudiobooksOverview(false);
    } else if (viewName === "library") {
      loadLocalLibrary("");
    } else if (viewName === "tv") {
      loadTvOverview();
    }
  }

  // --- Midio TV, HDMI-video, AirPlay TV (UxPlay), DLNA & Trådløs PC-skjermdeling ---
  function renderTvStatus(tv) {
    if (!tv) return;
    const hdmiBadge = document.getElementById("tv-hdmi-badge");
    const resBadge = document.getElementById("tv-res-badge");
    const uxBtn = document.getElementById("tv-toggle-uxplay");
    const dlnaBtn = document.getElementById("tv-toggle-dlna");
    const pauseBtn = document.getElementById("tv-btn-pause");
    const httpsHelper = document.getElementById("tv-https-helper");

    if (hdmiBadge && tv.hdmi) {
      if (tv.hdmi.connected) {
        const resPart = tv.hdmi.resolution ? ` • ${tv.hdmi.resolution}` : "";
        hdmiBadge.textContent = `${tx("HDMI tilkoblet", "HDMI connected")}${resPart}`;
        hdmiBadge.className = "rounded-full border border-emerald-400/50 bg-emerald-500/20 px-3 py-1 text-[11px] font-extrabold text-emerald-300";
      } else {
        hdmiBadge.textContent = tx("Ingen HDMI-skjerm oppdaget", "No HDMI display detected");
        hdmiBadge.className = "rounded-full border border-white/10 bg-white/[0.05] px-3 py-1 text-[11px] font-semibold text-zinc-400";
      }
    }
    if (resBadge && tv.max_resolution) {
      resBadge.textContent = trB(tv.max_resolution);
    }
    if (pauseBtn) {
      pauseBtn.textContent = tv.paused ? tx("Fortsett video", "Resume video") : tx("Pause video", "Pause video");
    }

    if (uxBtn && tv.uxplay && !uxBtn.disabled) {
      const on = Boolean(tv.uxplay.active);
      uxBtn.dataset.active = on ? "1" : "0";
      uxBtn.textContent = on ? tx("På", "On") : tx("Av", "Off");
      uxBtn.className = on
        ? "shrink-0 rounded-xl border border-emerald-400/50 bg-emerald-500/20 px-3.5 py-2 text-xs font-extrabold text-emerald-300 transition hover:bg-emerald-500/30"
        : "shrink-0 rounded-xl border border-white/10 bg-white/[0.06] px-3.5 py-2 text-xs font-extrabold text-zinc-300 transition hover:border-amber-400/50";
    }

    const bleBtn = document.getElementById("tv-toggle-ble");
    if (bleBtn && tv.ble_beacon && !bleBtn.disabled) {
      const on = Boolean(tv.ble_beacon.enabled);
      bleBtn.dataset.active = on ? "1" : "0";
      bleBtn.textContent = on ? tx("På", "On") : tx("Av", "Off");
      bleBtn.className = on
        ? "shrink-0 rounded-xl border border-emerald-400/50 bg-emerald-500/20 px-3.5 py-2 text-xs font-extrabold text-emerald-300 transition hover:bg-emerald-500/30"
        : "shrink-0 rounded-xl border border-white/10 bg-white/[0.06] px-3.5 py-2 text-xs font-extrabold text-zinc-300 transition hover:border-amber-400/50";
    }

    const miceBtn = document.getElementById("tv-toggle-mice");
    if (miceBtn && tv.mice && !miceBtn.disabled) {
      const on = Boolean(tv.mice.enabled);
      miceBtn.dataset.active = on ? "1" : "0";
      miceBtn.textContent = on ? tx("På", "On") : tx("Av", "Off");
      miceBtn.className = on
        ? "shrink-0 rounded-xl border border-emerald-400/50 bg-emerald-500/20 px-3.5 py-2 text-xs font-extrabold text-emerald-300 transition hover:bg-emerald-500/30"
        : "shrink-0 rounded-xl border border-white/10 bg-white/[0.06] px-3.5 py-2 text-xs font-extrabold text-zinc-300 transition hover:border-amber-400/50";
    }

    if (dlnaBtn && tv.dlna && !dlnaBtn.disabled) {
      const on = Boolean(tv.dlna.active);
      dlnaBtn.dataset.active = on ? "1" : "0";
      dlnaBtn.textContent = on ? tx("På", "On") : tx("Av", "Off");
      dlnaBtn.className = on
        ? "shrink-0 rounded-xl border border-emerald-400/50 bg-emerald-500/20 px-3.5 py-2 text-xs font-extrabold text-emerald-300 transition hover:bg-emerald-500/30"
        : "shrink-0 rounded-xl border border-white/10 bg-white/[0.06] px-3.5 py-2 text-xs font-extrabold text-zinc-300 transition hover:border-amber-400/50";
    }

    if (tv.conference) {
      const conf = tv.conference;
      const isConf = conf.mode === "conference";
      latestConferenceRequirePin = Boolean(conf.require_pin);
      if (conf.pin_code) {
        latestConferencePin = String(conf.pin_code);
      } else if (!isConf) {
        latestConferencePin = "";
      }

      const homeBtn = document.getElementById("tv-mode-home-btn");
      const confBtn = document.getElementById("tv-mode-conf-btn");
      if (homeBtn) {
        homeBtn.className = !isConf
          ? "rounded-xl bg-emerald-500 px-3.5 py-2 text-xs font-extrabold text-zinc-950 shadow transition"
          : "rounded-xl px-3.5 py-2 text-xs font-bold text-zinc-300 transition hover:bg-white/10 hover:text-white";
      }
      if (confBtn) {
        confBtn.className = isConf
          ? "rounded-xl bg-amber-500 px-3.5 py-2 text-xs font-extrabold text-zinc-950 shadow transition"
          : "rounded-xl px-3.5 py-2 text-xs font-bold text-zinc-300 transition hover:bg-white/10 hover:text-white";
      }

      const hudCb = document.getElementById("tv-hud-toggle-cb");
      if (hudCb) {
        hudCb.checked = Boolean(conf.show_standby_hud);
      }

      const rInput = document.getElementById("tv-room-name-input");
      if (rInput && document.activeElement !== rInput && conf.room_name) {
        rInput.value = conf.room_name;
      }

      const pinValEl = document.getElementById("tv-conf-pin-value");
      const rotBtn = document.getElementById("tv-rotate-pin-btn");
      if (pinValEl) {
        if (!isConf) {
          pinValEl.textContent = tx("ÅPEN", "OPEN");
          pinValEl.className = "mt-1 font-mono text-xl font-black tracking-widest text-emerald-300";
        } else if (conf.pin_code || latestConferencePin) {
          pinValEl.textContent = conf.pin_code || latestConferencePin;
          pinValEl.className = "mt-1 font-mono text-2xl font-black tracking-[0.22em] text-amber-300";
        } else {
          pinValEl.textContent = tx("Se TV", "On TV");
          pinValEl.className = "mt-1 font-mono text-lg font-black tracking-wider text-amber-200";
        }
      }
      if (rotBtn) {
        rotBtn.classList.toggle("hidden", !(isConf && isAdmin));
      }

      const inlinePin = document.getElementById("tv-inline-pin-input");
      if (inlinePin) {
        inlinePin.classList.toggle("hidden", !(isConf && !isAdmin));
      }

      const qrImg = document.getElementById("tv-conf-qr-img");
      const qrSig = `${conf.mode}|${conf.pin_code || latestConferencePin}|${isAdmin ? "1" : "0"}`;
      if (qrImg && qrSig !== lastQrSignature) {
        lastQrSignature = qrSig;
        qrImg.src = `/artwork/conference-qr.svg?t=${Date.now()}`;
      }

      const textsDetails = document.getElementById("tv-custom-texts-details");
      if (textsDetails) {
        textsDetails.classList.toggle("hidden", !isAdmin);
      }
      if (conf.texts && typeof conf.texts === "object") {
        document.querySelectorAll("input[data-conf-text-key]").forEach((inp) => {
          const k = inp.getAttribute("data-conf-text-key");
          if (k && Object.prototype.hasOwnProperty.call(conf.texts, k) && document.activeElement !== inp) {
            inp.value = conf.texts[k] ?? "";
          }
        });
      }
    }

    if (tv.hotspot) {
      const hs = tv.hotspot;
      const hsBadge = document.getElementById("tv-hotspot-status-badge");
      const hsBtn = document.getElementById("tv-toggle-hotspot");
      const hsForm = document.getElementById("tv-hotspot-form");
      const hsSsid = document.getElementById("tv-hotspot-ssid");
      const hsSec = document.getElementById("tv-hotspot-security");
      const hsPwGroup = document.getElementById("tv-hotspot-pw-group");
      const hsPw = document.getElementById("tv-hotspot-password");
      const hsIso = document.getElementById("tv-hotspot-isolate-cb");
      const hsQr = document.getElementById("tv-hotspot-qr-img");

      if (hsBadge) {
        if (!hs.dongle_present) {
          hsBadge.textContent = tx("Ingen USB-dongle", "No USB dongle");
          hsBadge.className = "rounded-full border border-white/10 bg-white/[0.05] px-2.5 py-0.5 font-mono text-[10px] font-semibold text-zinc-400";
        } else if (hs.active) {
          const bandStr = hs.band ? `${hs.band}${hs.channel ? ` ch ${hs.channel}` : ""}` : "AP";
          const secTag = hs.security_type === "open" ? ` • ${tx("Åpent", "Open")}` : "";
          const cliStr = `${hs.clients || 0} ${tx("tilkoblet", "connected")}`;
          hsBadge.textContent = `${hs.iface || "wlan1"} • ${bandStr}${secTag} • ${cliStr}`;
          hsBadge.className = "rounded-full border border-emerald-400/50 bg-emerald-500/20 px-2.5 py-0.5 font-mono text-[10px] font-extrabold text-emerald-300";
        } else {
          hsBadge.textContent = hs.last_error
            ? tx("Feil – se innstillinger", "Error")
            : `${hs.iface || "USB"} • ${tx("Av", "Off")}`;
          hsBadge.className = "rounded-full border border-amber-400/40 bg-amber-500/15 px-2.5 py-0.5 font-mono text-[10px] font-bold text-amber-200";
        }
      }

      if (hsBtn && !hsBtn.disabled) {
        const on = Boolean(hs.active);
        hsBtn.dataset.active = on ? "1" : "0";
        hsBtn.textContent = on ? tx("På", "On") : tx("Av", "Off");
        hsBtn.className = on
          ? "shrink-0 rounded-xl border border-emerald-400/50 bg-emerald-500/20 px-3.5 py-2 text-xs font-extrabold text-emerald-300 transition hover:bg-emerald-500/30"
          : "shrink-0 rounded-xl border border-white/10 bg-white/[0.06] px-3.5 py-2 text-xs font-extrabold text-zinc-300 transition hover:border-amber-400/50";
      }

      if (hsForm) {
        hsForm.classList.toggle("hidden", !isAdmin);
      }
      if (hsSsid && document.activeElement !== hsSsid && hs.ssid) {
        hsSsid.value = hs.ssid;
      }
      const secVal = hs.security_type === "open" ? "open" : "wpa_psk";
      if (hsSec && document.activeElement !== hsSec) {
        hsSec.value = secVal;
      }
      if (hsPwGroup) {
        hsPwGroup.classList.toggle("hidden", secVal === "open");
      }
      if (hsPw && document.activeElement !== hsPw && hs.password) {
        hsPw.value = hs.password;
      }
      if (hsIso) {
        hsIso.checked = hs.isolate_lan !== false;
      }
      if (hsQr) {
        const showQr = Boolean(isAdmin && hs.ssid && (secVal === "open" || hs.password));
        hsQr.classList.toggle("hidden", !showQr);
        const nextSig = `${hs.ssid}|${secVal}|${hs.password}|${isAdmin ? "1" : "0"}`;
        if (showQr && nextSig !== lastHotspotQrSig) {
          lastHotspotQrSig = nextSig;
          hsQr.src = `/artwork/hotspot-qr.svg?t=${Date.now()}`;
        }
      }
    }

    if (httpsHelper) {
      const canCapture = Boolean(navigator.mediaDevices && typeof navigator.mediaDevices.getDisplayMedia === "function");
      httpsHelper.classList.toggle("hidden", canCapture || window.isSecureContext);
    }
  }

  async function loadTvOverview() {
    loadMoviesOverview(false);
    const wrap = document.getElementById("tv-local-videos-list");
    if (isAdmin) {
      loadAdminTvWidgets(false);
    } else {
      syncTvWidgetsAdminVisibility();
    }
    try {
      const data = await apiRequest("/api/player/tv/videos");
      if (data.tv) renderTvStatus(data.tv);
      if (!wrap) return;
      clearChildren(wrap);
      const videos = data.videos || [];
      const localSec = document.getElementById("tv-local-videos-section");
      if (localSec) localSec.classList.toggle("hidden", !videos.length);
      if (!videos.length) {
        return;
      }

      videos.forEach((vid) => {
        const row = el("div", "glass-card flex items-center justify-between gap-3 rounded-2xl px-4 py-3");
        const left = el("div", "min-w-0 flex-1");
        left.appendChild(el("p", "truncate text-sm font-extrabold text-white", vid.title));
        left.appendChild(el("p", "mt-0.5 font-mono text-[11px] text-zinc-400", `${vid.format} • ${vid.size_mb} MB`));

        const playBtn = el(
          "button",
          "shrink-0 rounded-xl bg-amber-500 px-3.5 py-2 text-xs font-extrabold text-zinc-950 hover:bg-amber-400",
          tx("Spill på TV", "Play on TV")
        );
        playBtn.type = "button";
        playBtn.addEventListener("click", async () => {
          const pinVal = (document.getElementById("tv-inline-pin-input")?.value || "").trim();
          try {
            const res = await apiRequest("/api/player/tv/play-local", "POST", {
              path: vid.path,
              title: vid.title,
              pin: pinVal,
            });
            if (res.status) renderStatus(res.status);
            showToast(tx(`Spiller filmen «${vid.title}» på HDMI-TV!`, `Playing "${vid.title}" on HDMI TV!`));
          } catch (err) {
            if (err.status === 403) document.getElementById("tv-inline-pin-input")?.focus();
            showToast(err.message, true);
          }
        });

        row.appendChild(left);
        row.appendChild(playBtn);
        wrap.appendChild(row);
      });
    } catch (err) {
      showToast(err.message, true);
    }
  }

  async function applyConferenceConfig(payload) {
    if (!isAdmin) {
      pendingConferencePayload = payload;
      openModal("login-modal");
      document.getElementById("admin-pin-input")?.focus();
      return;
    }
    try {
      const res = await apiRequest("/api/player/tv/conference", "POST", payload);
      if (res.tv) renderTvStatus(res.tv);
      if (res.status) renderStatus(res.status);
      if (payload.mode === "conference") {
        showToast(
          tx(
            "Møteromsmodus aktivert! 4-sifret Rom-PIN og velkomstskjerm er nå klar.",
            "Meeting Room Mode enabled! 4-digit Room PIN and welcome screen are active."
          )
        );
      } else if (payload.mode === "home") {
        showToast(tx("Byttet til Hjemmemodus (uten PIN).", "Switched to Home Mode (no PIN)."));
      } else if (payload.rotate_pin_now) {
        showToast(tx("Genererte ny 4-sifret Rom-PIN!", "Generated new 4-digit Room PIN!"));
      } else if (payload.reset_texts) {
        if (res.tv?.conference?.texts) {
          document.querySelectorAll("input[data-conf-text-key]").forEach((inp) => {
            const k = inp.getAttribute("data-conf-text-key");
            if (k && Object.prototype.hasOwnProperty.call(res.tv.conference.texts, k)) {
              inp.value = res.tv.conference.texts[k] ?? "";
            }
          });
        }
        showToast(tx("Tilbakestilte tekster på TV og /cast til standard.", "Reset TV and /cast texts to defaults."));
      } else if (payload.texts) {
        showToast(tx("Oppdaterte tekster på TV-skjerm og /cast!", "Updated texts on TV screen and /cast!"));
      } else {
        showToast(tx("Møteromsinnstillinger oppdatert.", "Meeting room settings updated."));
      }
    } catch (err) {
      if (err.status === 401) {
        isAdmin = false;
        pendingConferencePayload = payload;
        openModal("login-modal");
        return;
      }
      showToast(err.message, true);
    }
  }

  async function applyHotspotConfig(payload) {
    if (!isAdmin) {
      pendingHotspotPayload = payload;
      openModal("login-modal");
      document.getElementById("admin-pin-input")?.focus();
      return;
    }
    const hsBtn = document.getElementById("tv-toggle-hotspot");
    if (hsBtn && Object.prototype.hasOwnProperty.call(payload, "enabled")) {
      hsBtn.disabled = true;
      hsBtn.textContent = payload.enabled ? tx("Starter...", "Starting...") : tx("Stopper...", "Stopping...");
    }
    try {
      const res = await apiRequest("/api/player/tv/hotspot", "POST", payload);
      if (hsBtn) hsBtn.disabled = false;
      if (res.tv) renderTvStatus(res.tv);
      if (res.status) renderStatus(res.status);
      if (payload.enabled === false) {
        showToast(tx("Direkte Møteroms-Wi-Fi deaktivert.", "Direct Room Wi-Fi disabled."));
      } else if (payload.regenerate_password) {
        showToast(tx("Genererte nytt WPA2-passord og oppdaterte TV-skjermen!", "Generated new WPA2 password and updated TV screen!"));
      } else {
        showToast(tx("Direkte 5 GHz Møteroms-Wi-Fi med Internett er oppdatert!", "Direct 5 GHz Room Wi-Fi with Internet updated!"));
      }
    } catch (err) {
      if (hsBtn) hsBtn.disabled = false;
      if (err.status === 401) {
        isAdmin = false;
        pendingHotspotPayload = payload;
        openModal("login-modal");
        return;
      }
      loadTvOverview();
      showToast(err.message, true);
    }
  }

  function isScreencastPeerConnected(pc) {
    if (!pc) return false;
    return (
      pc.iceConnectionState === "connected" ||
      pc.iceConnectionState === "completed" ||
      pc.connectionState === "connected"
    );
  }

  function syncScreencastUi() {
    const startBtn = document.getElementById("tv-start-screencast-btn");
    const freezeBtn = document.getElementById("tv-freeze-screencast-btn");
    const stopBtn = document.getElementById("tv-stop-screencast-btn");
    const statusTxt = document.getElementById("tv-screencast-status");

    startBtn?.classList.toggle("hidden", screencastActive);
    freezeBtn?.classList.toggle("hidden", !screencastActive);
    stopBtn?.classList.toggle("hidden", !screencastActive);

    if (freezeBtn) {
      freezeBtn.textContent = screencastFrozen
        ? tx("Fortsett visning", "Resume Live View")
        : tx("Frys bilde på TV", "Freeze Frame on TV");
    }
    if (statusTxt) {
      statusTxt.classList.toggle("hidden", !screencastActive);
      if (screencastActive) {
        statusTxt.textContent = screencastFrozen
          ? tx(
              "Bildet er fryst på TV-en – du kan jobbe privat på skjermen din.",
              "Frame is frozen on TV – you can work privately on your screen."
            )
          : tx(
              "WebRTC skjermdeling aktiv – sanntids bilde og lyd til HDMI-TV...",
              "WebRTC screen sharing active – real-time video and audio to HDMI TV..."
            );
      }
    }
  }

  async function startBrowserScreencast() {
    if (screencastActive) return;

    if (!navigator.mediaDevices || typeof navigator.mediaDevices.getDisplayMedia !== "function") {
      if (!window.isSecureContext) {
        document.getElementById("tv-https-helper")?.classList.remove("hidden");
        showToast(tx("Åpne https-lenken for å gi nettleseren tilgang til skjermopptak.", "Open the https link to allow browser screen capture."), true);
      } else {
        showToast(
          tx(
            "På mobil/nettbrett deler du skjerm via AirPlay Skjermdublering (iOS) eller Cast (Android).",
            "On phone/tablet, share your screen via AirPlay Screen Mirroring (iOS) or Cast (Android)."
          ),
          true
        );
      }
      return;
    }

    if (typeof RTCPeerConnection !== "function") {
      showToast(tx("Nettleseren støtter ikke sanntids WebRTC.", "Browser does not support real-time WebRTC."), true);
      return;
    }

    const inlinePinEl = document.getElementById("tv-inline-pin-input");
    const pinVal = (inlinePinEl?.value || "").trim();
    if (latestConferenceRequirePin && !isAdmin && !/^[0-9]{4}$/.test(pinVal)) {
      inlinePinEl?.classList.remove("hidden");
      inlinePinEl?.focus();
      showToast(tx("Skriv inn den 4-sifrede Rom-koden fra TV-skjermen.", "Enter the 4-digit Room PIN shown on the TV screen."), true);
      return;
    }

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

    const startBtn = document.getElementById("tv-start-screencast-btn");
    if (startBtn) startBtn.disabled = true;

    let pc = null;
    try {
      pc = new RTCPeerConnection({ iceServers: [] });
      stream.getVideoTracks().forEach((vt) => {
        try {
          if ("contentHint" in vt) vt.contentHint = "detail";
        } catch (_e) {}
      });
      stream.getTracks().forEach((trackItem) => pc.addTrack(trackItem, stream));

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
      if (pc.iceGatheringState !== "complete") {
        await new Promise((resolve) => {
          let done = false;
          const finish = () => {
            if (done) return;
            done = true;
            clearTimeout(t);
            pc.removeEventListener("icegatheringstatechange", onG);
            pc.removeEventListener("icecandidate", onCand);
            resolve();
          };
          const onG = () => {
            if (pc.iceGatheringState === "complete") finish();
          };
          const onCand = (ev) => {
            if (!ev.candidate) finish();
          };
          const t = setTimeout(finish, 1800);
          pc.addEventListener("icegatheringstatechange", onG);
          pc.addEventListener("icecandidate", onCand);
        });
      }

      const ans = await apiRequest("/api/player/tv/webrtc/offer", "POST", {
        sdp: pc.localDescription?.sdp || offer.sdp,
        type: "offer",
        label: tx("Trådløs Skjermdeling (WebRTC)", "Wireless Screen Sharing (WebRTC)"),
        pin: pinVal,
      });

      if (!ans || !ans.ok || !ans.sdp) {
        throw new Error(tx("Mottok ugyldig WebRTC-svar fra TV-mottakeren.", "Received invalid WebRTC answer from TV receiver."));
      }

      screencastSessionToken = String(ans.cast_session_token || "");
      await pc.setRemoteDescription({ type: "answer", sdp: ans.sdp });

      const okIce = await new Promise((resolve) => {
        if (isScreencastPeerConnected(pc)) return resolve(true);
        let done = false;
        const finish = (ok) => {
          if (done) return;
          done = true;
          clearTimeout(t);
          pc.removeEventListener("iceconnectionstatechange", onC);
          pc.removeEventListener("connectionstatechange", onC);
          resolve(ok);
        };
        const onC = () => {
          if (isScreencastPeerConnected(pc)) {
            finish(true);
          } else if (
            pc.iceConnectionState === "failed" ||
            pc.iceConnectionState === "closed" ||
            pc.connectionState === "failed" ||
            pc.connectionState === "closed"
          ) {
            finish(false);
          }
        };
        const t = setTimeout(() => finish(isScreencastPeerConnected(pc)), 6500);
        pc.addEventListener("iceconnectionstatechange", onC);
        pc.addEventListener("connectionstatechange", onC);
      });

      if (!okIce) {
        try {
          pc.close();
        } catch (_e) {}
        pc = null;
        apiRequest("/api/player/tv/screencast/stop", "POST", { cast_session_token: screencastSessionToken }).catch(() => {});
        screencastSessionToken = "";
        throw new Error(
          tx(
            "Kunne ikke opprette direkte UDP-videokanal til TV-en. Sjekk at enheten er på samme nettverk / Møteroms-Wi-Fi.",
            "Could not establish direct LAN UDP video path to the TV. Ensure your device is on the same network / Room Wi-Fi."
          )
        );
      }

      if (startBtn) startBtn.disabled = false;
      if (ans.status) renderStatus(ans.status);
      screencastStream = stream;
      screencastPeer = pc;
      screencastRecorder = null;
      screencastActive = true;
      screencastFrozen = false;
      syncScreencastUi();

      const onPeerChange = () => {
        if (!screencastActive || screencastPeer !== pc) return;
        if (isScreencastPeerConnected(pc)) {
          if (screencastDisconnectGrace) {
            clearTimeout(screencastDisconnectGrace);
            screencastDisconnectGrace = null;
          }
          return;
        }
        if (
          pc.iceConnectionState === "failed" ||
          pc.iceConnectionState === "closed" ||
          pc.connectionState === "failed" ||
          pc.connectionState === "closed"
        ) {
          if (screencastDisconnectGrace) {
            clearTimeout(screencastDisconnectGrace);
            screencastDisconnectGrace = null;
          }
          stopBrowserScreencast(true);
          return;
        }
        if ((pc.iceConnectionState === "disconnected" || pc.connectionState === "disconnected") && !screencastDisconnectGrace) {
          screencastDisconnectGrace = setTimeout(() => {
            screencastDisconnectGrace = null;
            if (screencastActive && screencastPeer === pc && !isScreencastPeerConnected(pc)) {
              stopBrowserScreencast(true);
            }
          }, 3800);
        }
      };
      pc.addEventListener("iceconnectionstatechange", onPeerChange);
      pc.addEventListener("connectionstatechange", onPeerChange);

      stream.getVideoTracks().forEach((trackItem) => {
        trackItem.addEventListener("ended", () => {
          if (screencastActive) stopBrowserScreencast(true);
        });
      });
      showToast(tx("Sanntids WebRTC-skjermdeling startet på TV!", "Real-time WebRTC screen sharing started on TV!"));
    } catch (err) {
      if (startBtn) startBtn.disabled = false;
      if (pc) {
        try {
          pc.close();
        } catch (_e) {}
      }
      stream.getTracks().forEach((t) => t.stop());
      if (err && (err.status === 403 || err.status === 429)) {
        inlinePinEl?.classList.remove("hidden");
        inlinePinEl?.focus();
      }
      showToast(err.message || tx("Skjermdeling ble avbrutt.", "Screen sharing was cancelled."), true);
    }
  }

  async function toggleBrowserScreencastFreeze() {
    if (!screencastActive) return;
    try {
      const payload = { action: "toggle_pause" };
      if (screencastSessionToken) payload.cast_session_token = screencastSessionToken;
      const res = await apiRequest("/api/player/tv/control", "POST", payload);
      screencastFrozen = Boolean(res.paused);
      if (screencastStream) {
        screencastStream.getVideoTracks().forEach((t) => {
          t.enabled = !screencastFrozen;
        });
        screencastStream.getAudioTracks().forEach((t) => {
          t.enabled = !screencastFrozen;
        });
      }
      syncScreencastUi();
    } catch (err) {
      showToast(err.message, true);
    }
  }

  async function stopBrowserScreencast(notifyServer = true) {
    const wasActive = screencastActive;
    screencastActive = false;
    screencastFrozen = false;
    if (screencastDisconnectGrace) {
      clearTimeout(screencastDisconnectGrace);
      screencastDisconnectGrace = null;
    }
    if (screencastPeer) {
      try {
        screencastPeer.close();
      } catch (_e) {}
      screencastPeer = null;
    }
    if (screencastRecorder) {
      try {
        if (screencastRecorder.state !== "inactive") screencastRecorder.stop();
      } catch (_e) {}
      screencastRecorder = null;
    }
    if (screencastStream) {
      screencastStream.getTracks().forEach((t) => t.stop());
      screencastStream = null;
    }

    syncScreencastUi();

    if (notifyServer && (wasActive || screencastSessionToken)) {
      const tok = screencastSessionToken;
      screencastSessionToken = "";
      try {
        const res = await apiRequest("/api/player/tv/screencast/stop", "POST", tok ? { cast_session_token: tok } : {});
        if (res.status) renderStatus(res.status);
        showToast(tx("Skjermdeling avsluttet.", "Screen sharing stopped."));
      } catch (_e) {
        // Stille
      }
    } else {
      screencastSessionToken = "";
    }
  }

  window.addEventListener("pagehide", () => {
    if (!screencastActive && !screencastSessionToken) return;
    const tok = screencastSessionToken;
    screencastSessionToken = "";
    screencastActive = false;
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
  });

  // --- Podkast-oversikt, Apple Podcasts-søk og episoder ---
  function renderPodcastFeedsGrid(feeds) {
    const grid = document.getElementById("podcast-feeds-grid");
    if (!grid) return;
    clearChildren(grid);
    if (!feeds || !feeds.length) {
      grid.appendChild(
        el(
          "p",
          "glass-inset col-span-full rounded-2xl p-4 text-xs text-zinc-400",
          tx(
            "Ingen podkaster fulgt akkurat nå. Søk i Apple Podcasts-feltet over for å legge til dine favoritter.",
            "No podcasts followed right now. Search the Apple Podcasts box above to add your favorites."
          )
        )
      );
      return;
    }
    feeds.forEach((pf) => {
      const btn = el(
        "button",
        "podcast-feed-card glass-card group flex items-center gap-3.5 rounded-2xl p-3.5 text-left transition"
      );
      btn.type = "button";
      btn.setAttribute("data-podcast-feed-id", String(pf.id));

      const img = document.createElement("img");
      img.src = `/logos/${encodeURIComponent(pf.logo_filename)}`;
      img.alt = pf.title;
      img.className = "h-14 w-14 shrink-0 rounded-xl border border-white/10 object-cover shadow-md";

      const txt = el("div", "min-w-0 flex-1");
      txt.appendChild(el("p", "truncate text-[10px] font-extrabold uppercase tracking-wider text-amber-400", pf.author || tx("Podkast", "Podcast")));
      txt.appendChild(el("h3", "mt-0.5 truncate text-sm font-extrabold text-white group-hover:text-amber-300", pf.title));
      txt.appendChild(el("p", "mt-0.5 line-clamp-1 text-xs text-zinc-400", pf.description || ""));

      btn.appendChild(img);
      btn.appendChild(txt);
      grid.appendChild(btn);
    });
  }

  let activePodcastSourceFilter = "all";
  let podcastSearchDebounceTimer = null;

  function makePodcastThumbElement(localArtworkUrl, title, sourceType) {
    if (localArtworkUrl) {
      const img = document.createElement("img");
      img.src = localArtworkUrl;
      img.alt = title || "Podkast";
      img.loading = "lazy";
      img.className = "h-12 w-12 shrink-0 rounded-xl border border-white/10 bg-zinc-900 object-cover shadow";
      return img;
    }
    const mono = (title || "P").trim().slice(0, 2).toUpperCase();
    return el(
      "div",
      sourceType === "nrk"
        ? "flex h-12 w-12 shrink-0 items-center justify-center rounded-xl border border-sky-400/35 bg-sky-500/15 font-mono text-xs font-black text-sky-200"
        : "flex h-12 w-12 shrink-0 items-center justify-center rounded-xl border border-purple-400/35 bg-purple-500/15 font-mono text-xs font-black text-purple-200",
      mono
    );
  }

  async function subscribePodcastItem(item, btnEl) {
    const isNrk = item.source === "nrk" || Boolean(item.nrk_series_id);
    if (btnEl) {
      btnEl.disabled = true;
      btnEl.textContent = tx("Lagrer...", "Saving...");
    }
    try {
      const payload = isNrk
        ? {
            feed_type: "nrk",
            nrk_series_id: item.nrk_series_id,
            nrk_kind: item.nrk_kind || "podcast",
            title: item.title,
            author: item.author || "NRK",
            description: item.description || item.genre || "NRK Radio",
            artwork_url: item.artwork_url || "",
          }
        : {
            feed_type: "rss",
            title: item.title,
            author: item.author || "Apple Podcasts",
            genre: item.genre || "",
            description: item.description || item.genre || "",
            rss_url: item.rss_url,
            artwork_url: item.artwork_url || "",
          };
      const res = await apiRequest("/api/player/podcasts/subscribe", "POST", payload);
      if (res.feed) {
        item.saved_feed_id = res.feed.id;
        await loadPodcastsOverview();
        openPodcastFeed(res.feed.id);
        showToast(tx(`Følger nå «${res.feed.title}»!`, `Now following "${res.feed.title}"!`));
      }
    } catch (err) {
      if (btnEl) {
        btnEl.disabled = false;
        btnEl.textContent = tx("+ Følg", "+ Follow");
      }
      showToast(err.message, true);
    }
  }

  async function openNrkSeriesPreview(item) {
    if (item.saved_feed_id && Number(item.saved_feed_id) > 0) {
      openPodcastFeed(Number(item.saved_feed_id));
      return;
    }
    const panel = document.getElementById("podcast-episodes-panel");
    const titleEl = document.getElementById("podcast-episodes-title");
    const listEl = document.getElementById("podcast-episodes-list");
    const unfollowBtn = document.getElementById("unfollow-podcast-btn");
    if (!panel || !listEl) return;

    currentOpenPodcastFeedId = 0;
    currentOpenPodcastTitle = item.title || "NRK";
    unfollowBtn?.classList.add("hidden");
    panel.classList.remove("hidden");
    if (titleEl) titleEl.textContent = `${item.title} (NRK)`;
    clearChildren(listEl);
    listEl.appendChild(el("p", "text-xs text-zinc-400", tx("Henter episoder fra NRK Radio...", "Fetching episodes from NRK Radio...")));
    try {
      panel.scrollIntoView({ behavior: "smooth", block: "nearest" });
    } catch (_e) {}

    try {
      const kind = encodeURIComponent(item.nrk_kind || "podcast");
      const data = await apiRequest(`/api/player/podcasts/nrk-preview/${encodeURIComponent(item.nrk_series_id)}?kind=${kind}`);
      clearChildren(listEl);

      // Hurtigrad øverst i forhåndsvisningen for å følge serien fast
      const followBar = el(
        "div",
        "mb-2 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-sky-400/30 bg-sky-500/10 px-3 py-2"
      );
      followBar.appendChild(
        el(
          "span",
          "text-xs text-sky-100",
          tx("Forhåndsvisning fra NRK – spill direkte eller legg til i Dine podkaster.", "NRK Preview – play any episode directly or follow this show.")
        )
      );
      const followNowBtn = el(
        "button",
        "rounded-lg bg-amber-500 px-3 py-1 text-xs font-extrabold text-zinc-950 hover:bg-amber-400",
        tx("+ Følg serien", "+ Follow show")
      );
      followNowBtn.type = "button";
      followNowBtn.addEventListener("click", () => subscribePodcastItem(item, followNowBtn));
      followBar.appendChild(followNowBtn);
      listEl.appendChild(followBar);

      const episodes = data.episodes || [];
      if (!episodes.length) {
        listEl.appendChild(el("p", "text-xs text-zinc-500", tx("Fant ingen episoder i denne NRK-serien.", "No episodes found in this NRK series.")));
        return;
      }

      episodes.forEach((ep) => {
        const row = el(
          "div",
          "flex flex-col justify-between gap-2.5 rounded-2xl border border-white/[0.06] bg-white/[0.03] p-3.5 sm:flex-row sm:items-center"
        );
        const info = el("div", "min-w-0 flex-1");
        info.appendChild(el("h4", "text-xs font-extrabold text-white sm:text-sm", ep.title));
        if (ep.subtitle) {
          info.appendChild(el("p", "mt-0.5 line-clamp-2 text-xs text-zinc-400", ep.subtitle));
        }
        const metaParts = [];
        if (ep.published_at) metaParts.push(ep.published_at);
        if (ep.duration_sec > 0) metaParts.push(formatCountdown(ep.duration_sec));
        if (ep.position_sec > 10 && !ep.completed) metaParts.push(`${tx("Ved", "At")} ${formatCountdown(ep.position_sec)}`);
        if (metaParts.length) {
          info.appendChild(el("p", "mt-1 font-mono text-[11px] text-amber-300/90", metaParts.join(" • ")));
        }

        const hasResume = ep.position_sec > 10 && !ep.completed;
        const playBtn = el(
          "button",
          "shrink-0 rounded-xl bg-amber-500 px-3.5 py-2 text-xs font-extrabold text-zinc-950 hover:bg-amber-400",
          hasResume ? `${tx("Fortsett", "Resume")} (${formatCountdown(ep.position_sec)})` : tx("▶ Spill nå", "▶ Play now")
        );
        playBtn.type = "button";
        playBtn.addEventListener("click", async () => {
          const orig = playBtn.textContent;
          playBtn.disabled = true;
          playBtn.textContent = tx("Starter...", "Starting...");
          await playPodcastEpisode({
            feed_id: 0,
            feed_title: item.title,
            episode_uid: ep.episode_uid,
            title: ep.title,
            subtitle: ep.subtitle || item.title,
            nrk_series_id: ep.nrk_series_id || item.nrk_series_id,
            nrk_episode_id: ep.nrk_episode_id,
            nrk_kind: ep.nrk_kind || item.nrk_kind || "podcast",
            artwork_url: item.artwork_url || "",
            duration_sec: ep.duration_sec || 0,
            resume: true,
          });
          playBtn.disabled = false;
          playBtn.textContent = orig;
        });

        row.appendChild(info);
        row.appendChild(playBtn);
        listEl.appendChild(row);
      });
    } catch (err) {
      clearChildren(listEl);
      listEl.appendChild(el("p", "text-xs text-rose-400", trB(err.message)));
    }
  }

  async function loadNrkPopularPodcasts() {
    const sec = document.getElementById("nrk-popular-section");
    const grid = document.getElementById("nrk-popular-grid");
    if (!sec || !grid) return;
    try {
      const data = await apiRequest("/api/player/podcasts/nrk-popular");
      const items = Array.isArray(data.popular) ? data.popular : [];
      clearChildren(grid);
      if (!items.length) {
        sec.classList.add("hidden");
        return;
      }
      sec.classList.remove("hidden");
      items.forEach((item) => {
        const card = el(
          "div",
          "glass-card flex w-56 shrink-0 flex-col justify-between gap-2.5 rounded-2xl p-3 transition sm:w-60"
        );
        const top = el("div", "flex items-center gap-2.5");
        top.appendChild(makePodcastThumbElement(item.local_artwork_url, item.title, "nrk"));
        const txt = el("div", "min-w-0 flex-1");
        txt.appendChild(el("p", "truncate text-[10px] font-extrabold uppercase tracking-wider text-sky-300", "NRK Radio"));
        txt.appendChild(el("h4", "truncate text-xs font-extrabold text-white sm:text-sm", item.title));
        top.appendChild(txt);
        card.appendChild(top);

        if (item.description) {
          card.appendChild(el("p", "line-clamp-2 text-[11px] leading-snug text-zinc-400", item.description));
        }

        const btnRow = el("div", "flex items-center gap-1.5 pt-0.5");
        const prevBtn = el(
          "button",
          "flex-1 rounded-xl border border-white/15 bg-white/[0.06] px-2.5 py-1.5 text-[11px] font-extrabold text-zinc-100 hover:border-amber-400/50 hover:bg-white/15",
          tx("Se episoder", "Browse episodes")
        );
        prevBtn.type = "button";
        prevBtn.addEventListener("click", () => openNrkSeriesPreview(item));
        btnRow.appendChild(prevBtn);

        const followBtn = el(
          "button",
          item.saved_feed_id
            ? "shrink-0 rounded-xl border border-emerald-400/40 bg-emerald-500/15 px-2.5 py-1.5 text-[11px] font-extrabold text-emerald-300"
            : "shrink-0 rounded-xl bg-amber-500 px-2.5 py-1.5 text-[11px] font-extrabold text-zinc-950 hover:bg-amber-400",
          item.saved_feed_id ? "✓" : "+"
        );
        followBtn.type = "button";
        followBtn.title = item.saved_feed_id ? tx("Følger allerede", "Already following") : tx("Følg podkast", "Follow podcast");
        followBtn.addEventListener("click", () => {
          if (item.saved_feed_id) {
            openPodcastFeed(item.saved_feed_id);
          } else {
            subscribePodcastItem(item, followBtn);
          }
        });
        btnRow.appendChild(followBtn);
        card.appendChild(btnRow);
        grid.appendChild(card);
      });
    } catch (_err) {
      // Stille ved offline lokalnett
    }
  }

  async function loadPodcastsOverview() {
    try {
      const data = await apiRequest("/api/player/podcasts");
      renderContinueListening(data.continue_listening || []);
      if (Array.isArray(data.feeds)) {
        renderPodcastFeedsGrid(data.feeds);
      }
      loadNrkPopularPodcasts();
    } catch (err) {
      showToast(err.message, true);
    }
  }

  async function searchApplePodcastsCatalog(query) {
    const box = document.getElementById("apple-podcast-results");
    const clearBtn = document.getElementById("podcast-search-clear-btn");
    if (!box) return;
    const q = (query || "").trim();
    clearBtn?.classList.toggle("hidden", !q);
    if (q.length < 2) {
      box.classList.add("hidden");
      clearChildren(box);
      return;
    }
    box.classList.remove("hidden");
    clearChildren(box);
    box.appendChild(
      el(
        "p",
        "py-2 text-xs text-zinc-400",
        tx("Søker i NRK Radio & Apple Podcasts...", "Searching NRK Radio & Apple Podcasts...")
      )
    );

    try {
      const data = await apiRequest(
        `/api/player/podcasts/search?q=${encodeURIComponent(q)}&source=${encodeURIComponent(activePodcastSourceFilter)}`
      );
      clearChildren(box);
      const seriesList = Array.isArray(data.series) ? data.series : [];
      const episodesList = Array.isArray(data.episodes) ? data.episodes : [];

      if (!seriesList.length && !episodesList.length) {
        box.appendChild(
          el(
            "p",
            "py-2 text-xs text-zinc-400",
            tx("Ingen treff i NRK eller Apple Podcasts på det søket.", "No matches in NRK or Apple Podcasts for that search.")
          )
        );
        return;
      }

      // 1. Direkte-spillbare NRK-enkeltepisoder (1 klikk uten å måtte følge først!)
      if (episodesList.length) {
        const epWrap = el("div", "space-y-2");
        epWrap.appendChild(
          el(
            "p",
            "px-1 text-[10px] font-extrabold uppercase tracking-wider text-emerald-300",
            tx("Episoder fra NRK – spill direkte med 1 klikk", "NRK Episodes – 1-click direct play")
          )
        );
        episodesList.slice(0, 8).forEach((ep) => {
          const row = el(
            "div",
            "flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-emerald-400/20 bg-emerald-500/[0.04] px-3 py-2.5"
          );
          const left = el("div", "flex min-w-0 flex-1 items-center gap-3");
          left.appendChild(makePodcastThumbElement(ep.local_artwork_url, ep.series_title || ep.title, "nrk"));
          const info = el("div", "min-w-0 flex-1");
          const badgeLine = el("div", "flex items-center gap-1.5");
          badgeLine.appendChild(
            el("span", "rounded bg-sky-500/20 px-1.5 py-0.5 text-[9px] font-black uppercase text-sky-300", "NRK EPISODE")
          );
          badgeLine.appendChild(el("span", "truncate text-[11px] font-bold text-amber-300", ep.series_title || "NRK Radio"));
          info.appendChild(badgeLine);
          info.appendChild(el("p", "mt-0.5 truncate text-xs font-extrabold text-white sm:text-sm", ep.title));
          if (ep.duration_sec > 0) {
            info.appendChild(el("p", "font-mono text-[10px] text-zinc-400", formatCountdown(ep.duration_sec)));
          }
          left.appendChild(info);

          const playNowBtn = el(
            "button",
            "shrink-0 rounded-xl bg-emerald-400 px-3.5 py-2 text-xs font-extrabold text-zinc-950 shadow hover:bg-emerald-300",
            tx("▶ Spill nå", "▶ Play now")
          );
          playNowBtn.type = "button";
          playNowBtn.addEventListener("click", async () => {
            const orig = playNowBtn.textContent;
            playNowBtn.disabled = true;
            playNowBtn.textContent = tx("Starter...", "Starting...");
            await playPodcastEpisode({
              feed_id: 0,
              feed_title: ep.series_title || "NRK Radio",
              episode_uid: ep.episode_uid,
              title: ep.title,
              subtitle: ep.series_title || "NRK Radio",
              nrk_series_id: ep.nrk_series_id,
              nrk_episode_id: ep.nrk_episode_id,
              nrk_kind: ep.nrk_kind || "podcast",
              artwork_url: ep.artwork_url || "",
              duration_sec: ep.duration_sec || 0,
              resume: true,
            });
            playNowBtn.disabled = false;
            playNowBtn.textContent = orig;
          });

          row.appendChild(left);
          row.appendChild(playNowBtn);
          epWrap.appendChild(row);
        });
        box.appendChild(epWrap);
      }

      // 2. Podkastserier & NRK Radioprogrammer
      if (seriesList.length) {
        const serWrap = el("div", "space-y-2");
        serWrap.appendChild(
          el(
            "p",
            "px-1 text-[10px] font-extrabold uppercase tracking-wider text-amber-300",
            tx("Podkastserier & Radioprogrammer", "Podcast Series & Radio Shows")
          )
        );
        seriesList.forEach((item) => {
          const isNrk = item.source === "nrk";
          const row = el(
            "div",
            "flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-white/[0.08] bg-white/[0.03] px-3 py-2.5"
          );
          const left = el("div", "flex min-w-0 flex-1 items-center gap-3");
          left.appendChild(makePodcastThumbElement(item.local_artwork_url, item.title, item.source));

          const info = el("div", "min-w-0 flex-1");
          const topLine = el("div", "flex items-center gap-1.5");
          topLine.appendChild(
            el(
              "span",
              isNrk
                ? "rounded bg-sky-500/20 px-1.5 py-0.5 text-[9px] font-black uppercase text-sky-300"
                : "rounded bg-purple-500/20 px-1.5 py-0.5 text-[9px] font-black uppercase text-purple-300",
              isNrk ? (item.nrk_kind === "series" ? "NRK SERIE" : "NRK PODKAST") : "APPLE"
            )
          );
          topLine.appendChild(el("p", "truncate text-xs font-extrabold text-white sm:text-sm", item.title));
          info.appendChild(topLine);

          const metaParts = [item.author, item.description || item.genre];
          if (item.episode_count > 0) metaParts.push(`${item.episode_count} ep.`);
          info.appendChild(el("p", "mt-0.5 truncate text-[11px] text-zinc-400", metaParts.filter(Boolean).join(" • ")));
          left.appendChild(info);

          const actions = el("div", "flex shrink-0 items-center gap-1.5");
          if (isNrk && !item.saved_feed_id) {
            const previewBtn = el(
              "button",
              "rounded-xl border border-white/15 bg-white/[0.06] px-3 py-1.5 text-xs font-bold text-zinc-100 hover:border-amber-400/50 hover:bg-white/15",
              tx("Se episoder", "Browse episodes")
            );
            previewBtn.type = "button";
            previewBtn.addEventListener("click", () => openNrkSeriesPreview(item));
            actions.appendChild(previewBtn);
          }

          const actionBtn = el(
            "button",
            item.saved_feed_id
              ? "rounded-xl border border-emerald-400/40 bg-emerald-500/15 px-3 py-1.5 text-xs font-extrabold text-emerald-300 hover:bg-emerald-500/25"
              : "rounded-xl bg-amber-500 px-3 py-1.5 text-xs font-extrabold text-zinc-950 hover:bg-amber-400",
            item.saved_feed_id ? tx("✓ Åpne", "✓ Open") : tx("+ Følg", "+ Follow")
          );
          actionBtn.type = "button";
          actionBtn.addEventListener("click", () => {
            if (item.saved_feed_id) {
              openPodcastFeed(item.saved_feed_id);
            } else {
              subscribePodcastItem(item, actionBtn);
            }
          });
          actions.appendChild(actionBtn);

          row.appendChild(left);
          row.appendChild(actions);
          serWrap.appendChild(row);
        });
        box.appendChild(serWrap);
      }
    } catch (err) {
      clearChildren(box);
      box.appendChild(el("p", "py-2 text-xs text-rose-400", trB(err.message)));
    }
  }

  function renderContinueListening(items) {
    const sec = document.getElementById("podcast-continue-section");
    const wrap = document.getElementById("podcast-continue-list");
    if (!sec || !wrap) return;
    clearChildren(wrap);
    if (!items.length) {
      sec.classList.add("hidden");
      return;
    }
    sec.classList.remove("hidden");

    items.forEach((item) => {
      const card = el("div", "glass-card flex flex-col justify-between gap-3 rounded-2xl p-4");
      const top = el("div", "flex items-center gap-3");
      if (item.logo_filename) {
        const img = document.createElement("img");
        img.src = `/logos/${encodeURIComponent(item.logo_filename)}`;
        img.alt = item.feed_title || tx("Podkast", "Podcast");
        img.className = "h-12 w-12 shrink-0 rounded-xl border border-white/10 object-cover";
        top.appendChild(img);
      }
      const txt = el("div", "min-w-0 flex-1");
      txt.appendChild(el("p", "truncate text-[10px] font-extrabold uppercase tracking-wider text-emerald-400", item.feed_title || tx("Podkast", "Podcast")));
      txt.appendChild(el("p", "mt-0.5 truncate text-xs font-extrabold text-white", item.episode_title));
      top.appendChild(txt);
      card.appendChild(top);

      const bottom = el("div", "space-y-2");
      const prog = document.createElement("progress");
      prog.className = "midio-progress h-1.5 w-full";
      prog.max = Math.max(100, Number(item.duration_sec) || 1800);
      prog.value = Math.min(prog.max, Number(item.position_sec) || 0);
      bottom.appendChild(prog);

      const row = el("div", "flex items-center justify-between");
      row.appendChild(
        el(
          "span",
          "font-mono text-[11px] text-zinc-400",
          `${tx("Ved", "At")} ${formatCountdown(item.position_sec)}${item.duration_sec ? " / " + formatCountdown(item.duration_sec) : ""}`
        )
      );
      const playBtn = el(
        "button",
        "rounded-xl bg-amber-500 px-3 py-1 text-xs font-extrabold text-zinc-950 hover:bg-amber-400",
        tx("Fortsett", "Resume")
      );
      playBtn.type = "button";
      playBtn.addEventListener("click", () => {
        playPodcastEpisode({
          feed_id: item.feed_id || 0,
          feed_title: item.feed_title,
          episode_uid: item.episode_uid,
          title: item.episode_title,
          audio_url: item.audio_url,
          duration_sec: item.duration_sec || 0,
          resume: true,
        });
      });
      row.appendChild(playBtn);
      bottom.appendChild(row);
      card.appendChild(bottom);
      wrap.appendChild(card);
    });
  }

  async function openPodcastFeed(feedId) {
    const panel = document.getElementById("podcast-episodes-panel");
    const titleEl = document.getElementById("podcast-episodes-title");
    const listEl = document.getElementById("podcast-episodes-list");
    const appleResultsBox = document.getElementById("apple-podcast-results");
    if (!panel || !listEl) return;

    // Skjul søkeresultatlisten når brukeren åpner en podkast, så episodelisten dukker opp rett i synsfeltet
    if (appleResultsBox) {
      appleResultsBox.classList.add("hidden");
    }

    document.querySelectorAll("[data-podcast-feed-id]").forEach((card) => {
      const cid = Number(card.getAttribute("data-podcast-feed-id") || "0");
      card.classList.toggle("station-active-ring", cid === Number(feedId));
    });

    panel.classList.remove("hidden");
    document.getElementById("unfollow-podcast-btn")?.classList.remove("hidden");
    if (titleEl) titleEl.textContent = tx("Laster episoder...", "Loading episodes...");
    clearChildren(listEl);
    listEl.appendChild(el("p", "text-xs text-zinc-400", tx("Henter ferske episoder...", "Fetching latest episodes...")));
    try {
      panel.scrollIntoView({ behavior: "smooth", block: "nearest" });
    } catch (_e) {
      // Stille på eldre nettlesere
    }

    try {
      const data = await apiRequest(`/api/player/podcasts/${feedId}/episodes`);
      const feed = data.feed || {};
      currentOpenPodcastFeedId = Number(feed.id || feedId);
      currentOpenPodcastTitle = feed.title || tx("Podkast", "Podcast");
      if (titleEl) titleEl.textContent = feed.title || tx("Episoder", "Episodes");
      clearChildren(listEl);

      const episodes = data.episodes || [];
      if (!episodes.length) {
        listEl.appendChild(el("p", "text-xs text-zinc-500", tx("Fant ingen episoder i denne strømmen.", "No episodes found in this feed.")));
        return;
      }

      episodes.forEach((ep) => {
        const row = el(
          "div",
          "flex flex-col justify-between gap-2.5 rounded-2xl border border-white/[0.06] bg-white/[0.03] p-3.5 sm:flex-row sm:items-center"
        );
        const info = el("div", "min-w-0 flex-1");
        info.appendChild(el("h4", "text-xs font-extrabold text-white sm:text-sm", ep.title));
        if (ep.subtitle) {
          info.appendChild(el("p", "mt-0.5 line-clamp-2 text-xs text-zinc-400", ep.subtitle));
        }
        const metaParts = [];
        if (ep.duration_sec > 0) metaParts.push(`${tx("Varighet", "Duration")} ${formatCountdown(ep.duration_sec)}`);
        if (ep.position_sec > 10 && !ep.completed) {
          metaParts.push(`${tx("Lyttet til", "Listened")} ${formatCountdown(ep.position_sec)}`);
        } else if (ep.completed) {
          metaParts.push(tx("Ferdig lyttet", "Completed"));
        }
        if (metaParts.length) {
          info.appendChild(el("p", "mt-1 font-mono text-[11px] text-amber-300/90", metaParts.join(" • ")));
        }

        const actions = el("div", "flex shrink-0 items-center gap-1.5");
        const hasResume = ep.position_sec > 10 && !ep.completed;
        const playBtn = el(
          "button",
          "rounded-xl bg-amber-500 px-3.5 py-2 text-xs font-extrabold text-zinc-950 hover:bg-amber-400",
          hasResume ? `${tx("Fortsett", "Resume")} (${formatCountdown(ep.position_sec)})` : tx("Spill", "Play")
        );
        playBtn.type = "button";
        playBtn.addEventListener("click", async () => {
          const origLabel = playBtn.textContent;
          playBtn.disabled = true;
          playBtn.textContent = tx("Starter...", "Starting...");
          await playPodcastEpisode({
            feed_id: feed.id,
            feed_title: feed.title,
            episode_uid: ep.episode_uid,
            title: ep.title,
            subtitle: ep.subtitle,
            nrk_series_id: ep.nrk_series_id || "",
            nrk_episode_id: ep.nrk_episode_id || "",
            audio_url: ep.audio_url || "",
            duration_sec: ep.duration_sec || 0,
            resume: true,
          });
          playBtn.disabled = false;
          playBtn.textContent = origLabel;
        });
        actions.appendChild(playBtn);

        if (hasResume) {
          const restartBtn = el(
            "button",
            "rounded-xl border border-white/10 bg-white/[0.05] px-2.5 py-2 text-xs font-semibold text-zinc-300 hover:bg-white/10",
            tx("Fra start", "From start")
          );
          restartBtn.type = "button";
          restartBtn.addEventListener("click", () => {
            playPodcastEpisode({
              feed_id: feed.id,
              feed_title: feed.title,
              episode_uid: ep.episode_uid,
              title: ep.title,
              subtitle: ep.subtitle,
              nrk_series_id: ep.nrk_series_id || "",
              nrk_episode_id: ep.nrk_episode_id || "",
              audio_url: ep.audio_url || "",
              duration_sec: ep.duration_sec || 0,
              resume: false,
            });
          });
          actions.appendChild(restartBtn);
        }

        row.appendChild(info);
        row.appendChild(actions);
        listEl.appendChild(row);
      });
    } catch (err) {
      clearChildren(listEl);
      listEl.appendChild(el("p", "text-xs text-rose-400", trB(err.message)));
    }
  }

  async function playPodcastEpisode(payload) {
    try {
      const res = await apiRequest("/api/player/podcasts/play", "POST", payload);
      if (res.status) renderStatus(res.status);
      if (res.resumed_at_sec && res.resumed_at_sec > 5) {
        showToast(tx(`Fortsetter podkast fra ${formatCountdown(res.resumed_at_sec)}`, `Resuming podcast at ${formatCountdown(res.resumed_at_sec)}`));
      } else {
        showToast(tx("Starter podkastepisode...", "Starting podcast episode..."));
      }
    } catch (err) {
      showToast(err.message, true);
    }
  }

  // --- Lokalt FLAC / ALAC / MP3-musikkbibliotek + Flerfil- & Mappeopplasting ---
  let localLibraryAllTracks = [];
  let activeLocalLibraryFolder = "";
  let localLibraryPlayQueue = [];
  let localLibraryPlayIndex = -1;
  const libUploadState = {
    running: false,
    abortRequested: false,
    activeUploadId: "",
    activeAbortCtrl: null,
    queue: [],
    doneFiles: 0,
    totalFiles: 0,
    doneBytes: 0,
    totalBytes: 0,
  };

  const ALLOWED_LIB_UPLOAD_EXT_RE = /\.(flac|mp3|m4a|wav|ogg|opus|aac|alac|aiff|aif|ape|wv|dsf|dff|lrc|jpg|jpeg|png|webp)$/i;
  const IGNORED_LIB_FILE_RE = /^(\.|thumbs\.db$|desktop\.ini$|midio_live_bridge$)/i;

  function formatBytesHuman(bytes) {
    const b = Math.max(0, Number(bytes) || 0);
    if (b >= 1024 * 1024 * 1024) return `${(b / (1024 ** 3)).toFixed(2)} GB`;
    if (b >= 1024 * 1024) return `${(b / (1024 ** 2)).toFixed(1)} MB`;
    if (b >= 1024) return `${Math.round(b / 1024)} KB`;
    return `${b} B`;
  }

  function updateLibraryDiskBadge(disk) {
    const badge = document.getElementById("lib-disk-free-badge");
    if (!badge) return;
    if (disk && Number(disk.total_gb) > 0) {
      badge.textContent = `${disk.free_gb} GB ${tx("ledig", "free")}`;
      badge.classList.remove("hidden");
    }
  }

  async function playLocalLibraryTrackAt(queueList, idx) {
    if (!Array.isArray(queueList) || idx < 0 || idx >= queueList.length) return;
    localLibraryPlayQueue = queueList.slice();
    localLibraryPlayIndex = idx;
    const tr = localLibraryPlayQueue[idx];
    try {
      const res = await apiRequest("/api/player/library/play", "POST", tr);
      if (res.status) renderStatus(res.status);
      showToast(tx(`Spiller «${tr.title}»`, `Playing "${tr.title}"`));
    } catch (err) {
      showToast(err.message, true);
    }
  }

  const musicSmbState = {
    authMode: "anonymous",
    formTouched: false,
    activeNasSmbFolder: "",
    lastInfo: null,
  };

  function autoSplitSmbUncInputs(hostInp, shareInp, subInp) {
    if (!hostInp) return;
    let raw = String(hostInp.value || "").trim();
    if (!raw) return;
    if (/^(smb|cifs):\/\//i.test(raw)) {
      try {
        const u = new URL(raw);
        const segs = decodeURIComponent(u.pathname || "").split("/").filter(Boolean);
        if (u.hostname) hostInp.value = u.hostname;
        if (segs.length >= 1 && shareInp && !shareInp.value.trim()) {
          shareInp.value = segs[0];
          if (segs.length >= 2 && subInp && !subInp.value.trim()) {
            subInp.value = segs.slice(1).join("/");
          }
        }
      } catch (_e) {}
      return;
    }
    const norm = raw.replace(/\\/g, "/");
    if (norm.startsWith("//") || norm.replace(/^\/+|\/+$/g, "").includes("/")) {
      const segs = norm.replace(/^\/+|\/+$/g, "").split("/").filter(Boolean);
      if (segs.length >= 1) {
        hostInp.value = segs[0];
        if (segs.length >= 2 && shareInp && !shareInp.value.trim()) {
          shareInp.value = segs[1];
          if (segs.length >= 3 && subInp && !subInp.value.trim()) {
            subInp.value = segs.slice(2).join("/");
          }
        }
      }
    }
  }

  function setMusicSmbAuthMode(mode) {
    const clean = mode === "credentials" ? "credentials" : "anonymous";
    musicSmbState.authMode = clean;
    document.querySelectorAll(".msmb-auth-mode-btn").forEach((btn) => {
      const on = btn.getAttribute("data-msmb-auth") === clean;
      btn.className = on
        ? "msmb-auth-mode-btn rounded-xl bg-amber-500 px-3 py-1.5 text-xs font-extrabold text-zinc-950 shadow"
        : "msmb-auth-mode-btn rounded-xl px-3 py-1.5 text-xs font-bold text-zinc-300 hover:text-white";
    });
    const proto = document.getElementById("music-smb-proto")?.value || "smb";
    document.getElementById("music-smb-creds-wrap")?.classList.toggle("hidden", proto === "nfs");
    document.getElementById("music-smb-user-pass-row")?.classList.toggle("hidden", proto === "nfs" || clean !== "credentials");
  }

  function renderMusicSmbSummary(smb) {
    if (!smb || typeof smb !== "object") return;
    musicSmbState.lastInfo = smb;
    const mounted = Boolean(smb.mount?.mounted);
    const sharePath = smb.host
      ? `//${smb.host}/${smb.share || ""}${smb.subdir ? "/" + smb.subdir : ""}`
      : (smb.mount?.source || "");
    const authTag = smb.auth_mode === "credentials"
      ? tx("Brukernavn/passord", "Credentials")
      : tx("Anonym / Gjest", "Anonymous / Guest");

    ["music-smb-state-dot", "nas-smb-dot"].forEach((id) => {
      const dot = document.getElementById(id);
      if (dot) {
        dot.className = mounted
          ? "h-2.5 w-2.5 rounded-full bg-emerald-400 shadow-[0_0_8px_rgba(52,211,153,0.9)]"
          : "h-2.5 w-2.5 rounded-full bg-zinc-500";
      }
    });

    const badge = document.getElementById("music-smb-status-badge");
    if (badge) {
      badge.textContent = mounted
        ? `${tx("Tilkoblet", "Mounted")} (${(smb.protocol || "smb").toUpperCase()})`
        : tx("Ikke tilkoblet", "Not mounted");
      badge.className = mounted
        ? "shrink-0 self-start whitespace-nowrap rounded-full border border-emerald-400/40 bg-emerald-500/15 px-3 py-1 font-mono text-[11px] font-bold text-emerald-200"
        : "shrink-0 self-start whitespace-nowrap rounded-full border border-white/12 bg-white/[0.06] px-3 py-1 font-mono text-[11px] font-bold text-zinc-300";
    }

    const msg = document.getElementById("music-smb-status-msg");
    if (msg) {
      msg.textContent = mounted && sharePath ? `${sharePath} • ${authTag}` : "";
    }

    const nasSub = document.getElementById("nas-smb-subline");
    if (nasSub) {
      nasSub.textContent = mounted && sharePath
        ? `${tx("Tilkoblet", "Mounted")}: ${sharePath} (${authTag})`
        : tx("Ingen SMB-mappe tilkoblet ennå – trykk «SMB-mappe» for å koble til anonymt eller med passord.", "No SMB share mounted yet — tap 'SMB Share' to connect anonymously or with credentials.");
    }

    const admSum = document.getElementById("admin-music-smb-summary");
    if (admSum) {
      admSum.textContent = mounted && sharePath
        ? `${tx("Tilkoblet", "Mounted")}: ${sharePath} (${authTag})`
        : tx("Ikke tilkoblet", "Not mounted");
    }

    const pwInp = document.getElementById("music-smb-pass");
    if (pwInp) {
      pwInp.placeholder = smb.has_password
        ? tx("•••••••• (lagret kryptert – tomt beholder)", "•••••••• (saved encrypted — blank keeps)")
        : tx("SMB-passord (krypteres)", "SMB password (encrypted)");
    }

    if (!musicSmbState.formTouched) {
      const pSel = document.getElementById("music-smb-proto");
      const hInp = document.getElementById("music-smb-host");
      const sInp = document.getElementById("music-smb-share");
      const subInp = document.getElementById("music-smb-subdir");
      const uInp = document.getElementById("music-smb-user");
      const dInp = document.getElementById("music-smb-domain");
      const vSel = document.getElementById("music-smb-vers");
      if (pSel && smb.protocol) pSel.value = smb.protocol;
      if (hInp && smb.host != null) hInp.value = smb.host || "";
      if (sInp && smb.share != null) sInp.value = smb.share || "";
      if (subInp && smb.subdir != null) subInp.value = smb.subdir || "";
      if (uInp && smb.username != null) uInp.value = smb.username || "";
      if (dInp && smb.domain != null) dInp.value = smb.domain || "";
      if (vSel && smb.smb_version) vSel.value = smb.smb_version;
      setMusicSmbAuthMode(smb.auth_mode || (smb.username ? "credentials" : "anonymous"));
    }
  }

  async function openAdminSettingsTab(tabId = "tab-hardware", focusSelector = "") {
    if (isAdmin) {
      openModal("admin-modal");
      activateAdminTab(tabId);
      await loadAdminOverview();
      if (focusSelector) {
        document.querySelector(focusSelector)?.focus();
      }
    } else {
      pendingAdminTabAfterLogin = tabId;
      pendingAdminFocusSelector = focusSelector;
      openModal("login-modal");
      document.getElementById("admin-pin-input")?.focus();
    }
  }

  function renderLocalLibraryList(tracks, folders) {
    const wrap = document.getElementById("library-tracks-list");
    const foldersBar = document.getElementById("library-folders-bar");
    const playAllBtn = document.getElementById("lib-play-all-btn");
    if (!wrap) return;

    const cleanFolderDisplay = (rawFolder) => {
      const fStr = String(rawFolder || "").trim();
      if (fStr === "SMB") return tx("Delt mappe", "Shared folder");
      if (fStr.startsWith("SMB/")) return fStr.slice(4);
      return fStr;
    };

    if (foldersBar) {
      clearChildren(foldersBar);
      if (Array.isArray(folders) && folders.length > 0) {
        const makeFolderChip = (folderVal, labelText) => {
          const act = activeLocalLibraryFolder === folderVal;
          const chip = el(
            "button",
            act
              ? "rounded-full bg-white/15 px-3 py-1 text-xs font-extrabold text-white shadow transition"
              : "rounded-full border border-white/10 bg-white/[0.04] px-3 py-1 text-xs font-semibold text-zinc-400 transition hover:bg-white/10 hover:text-white",
            labelText
          );
          chip.type = "button";
          chip.addEventListener("click", () => {
            activeLocalLibraryFolder = folderVal;
            renderLocalLibraryList(localLibraryAllTracks, folders);
          });
          return chip;
        };
        foldersBar.appendChild(makeFolderChip("", `${tx("Alle", "All")} (${tracks.length})`));
        (folders || []).forEach((f) => {
          foldersBar.appendChild(makeFolderChip(f.name, `📁 ${cleanFolderDisplay(f.name)} (${f.count})`));
        });
      }
    }

    clearChildren(wrap);
    const filtered = activeLocalLibraryFolder
      ? tracks.filter((t) => (t.folder || "") === activeLocalLibraryFolder)
      : tracks;

    if (playAllBtn) {
      playAllBtn.classList.toggle("hidden", filtered.length === 0);
      playAllBtn.onclick = () => playLocalLibraryTrackAt(filtered, 0);
    }

    if (!filtered.length) {
      wrap.appendChild(
        el(
          "p",
          "glass-inset rounded-2xl p-5 text-center text-xs text-zinc-400",
          tx(
            "Ingen musikkfiler i biblioteket ennå. Last opp filer/mapper over, eller legg til delt nettverksmappe under Innstillinger → Lagring.",
            "No music files in the library yet. Upload files/folders above, or connect a shared folder under Settings → Storage."
          )
        )
      );
      return;
    }

    filtered.forEach((tr, idx) => {
      const row = el(
        "div",
        "glass-card flex items-center justify-between gap-3 rounded-2xl px-4 py-3 transition"
      );
      const left = el("div", "min-w-0 flex-1");
      left.appendChild(el("p", "truncate text-sm font-extrabold text-white", tr.title));
      const subParts = [tr.artist, tr.album || cleanFolderDisplay(tr.folder)].filter(Boolean);
      left.appendChild(el("p", "mt-0.5 truncate text-xs text-zinc-400", subParts.join(" • ")));

      const right = el("div", "flex shrink-0 items-center gap-2.5");
      right.appendChild(
        el(
          "span",
          "hidden rounded-full border border-white/10 bg-black/40 px-2.5 py-0.5 font-mono text-[10px] font-bold text-amber-300 sm:inline",
          `${tr.codec || "FLAC"}${tr.duration_sec ? " • " + formatCountdown(tr.duration_sec) : ""}`
        )
      );
      const playBtn = el(
        "button",
        "rounded-full border border-white/15 bg-white/[0.14] px-4 py-1.5 text-xs font-extrabold text-white shadow transition hover:bg-white/[0.22] active:scale-95",
        tx("Spill", "Play")
      );
      playBtn.type = "button";
      playBtn.addEventListener("click", () => playLocalLibraryTrackAt(filtered, idx));
      right.appendChild(playBtn);

      row.appendChild(left);
      row.appendChild(right);
      wrap.appendChild(row);
    });
  }

  async function loadLocalLibrary(query = "") {
    const wrap = document.getElementById("library-tracks-list");
    if (!wrap) return;
    try {
      const data = await apiRequest(`/api/player/library?q=${encodeURIComponent(query)}`);
      localLibraryAllTracks = Array.isArray(data.tracks) ? data.tracks : [];
      const folders = Array.isArray(data.folders) ? data.folders : [];
      if (activeLocalLibraryFolder && !folders.some((f) => f.name === activeLocalLibraryFolder)) {
        activeLocalLibraryFolder = "";
      }
      if (data.smb) renderMusicSmbSummary(data.smb);
      updateLibraryDiskBadge(data.disk);
      renderLocalLibraryList(localLibraryAllTracks, folders);
    } catch (err) {
      showToast(err.message, true);
    }
  }

  function randomUploadId() {
    const arr = new Uint8Array(9);
    if (window.crypto && window.crypto.getRandomValues) {
      window.crypto.getRandomValues(arr);
    } else {
      for (let i = 0; i < arr.length; i += 1) arr[i] = Math.floor(Math.random() * 256);
    }
    return Array.from(arr, (b) => b.toString(16).padStart(2, "0")).join("");
  }

  function shouldAcceptLibraryFile(relPath, fileName) {
    const cleanName = String(fileName || "").trim();
    if (!cleanName || IGNORED_LIB_FILE_RE.test(cleanName)) return false;
    const parts = String(relPath || cleanName).replace(/\\/g, "/").split("/").filter(Boolean);
    if (parts.some((seg) => IGNORED_LIB_FILE_RE.test(seg))) return false;
    return ALLOWED_LIB_UPLOAD_EXT_RE.test(cleanName);
  }

  async function collectDroppedEntries(dataTransfer) {
    const out = [];
    const items = Array.from(dataTransfer?.items || []);
    const entries = items
      .map((it) => (typeof it.webkitGetAsEntry === "function" ? it.webkitGetAsEntry() : null))
      .filter(Boolean);

    if (!entries.length) {
      Array.from(dataTransfer?.files || []).forEach((file) => {
        const rel = file.webkitRelativePath || file.name;
        if (shouldAcceptLibraryFile(rel, file.name)) {
          out.push({ file, relPath: rel });
        }
      });
      return out;
    }

    const walkEntry = async (entry, prefix) => {
      if (entry.isFile) {
        await new Promise((resolve) => {
          entry.file(
            (file) => {
              const rel = prefix ? `${prefix}/${file.name}` : file.name;
              if (shouldAcceptLibraryFile(rel, file.name)) {
                out.push({ file, relPath: rel });
              }
              resolve();
            },
            () => resolve()
          );
        });
      } else if (entry.isDirectory) {
        if (IGNORED_LIB_FILE_RE.test(entry.name)) return;
        const dirPrefix = prefix ? `${prefix}/${entry.name}` : entry.name;
        const reader = entry.createReader();
        while (true) {
          // readEntries returnerer maks ~100 oppføringer per kall i Chromium/WebKit, så vi leser til tom liste
          const batch = await new Promise((resolve) => {
            reader.readEntries(
              (res) => resolve(Array.isArray(res) ? res : []),
              () => resolve([])
            );
          });
          if (!batch.length) break;
          for (const child of batch) {
            await walkEntry(child, dirPrefix);
          }
        }
      }
    };

    for (const ent of entries) {
      await walkEntry(ent, "");
    }
    return out;
  }

  function updateLibUploadProgressUi(currentRelPath, currentUploadedInFile = 0) {
    const box = document.getElementById("lib-upload-progress-box");
    const titleEl = document.getElementById("lib-upload-status-title");
    const subEl = document.getElementById("lib-upload-status-sub");
    const barEl = document.getElementById("lib-upload-progress-bar");
    if (!box) return;
    box.classList.toggle("hidden", !libUploadState.running);
    if (!libUploadState.running) return;

    const totalB = Math.max(1, libUploadState.totalBytes);
    const doneB = Math.min(totalB, libUploadState.doneBytes + currentUploadedInFile);
    const pct = Math.max(0, Math.min(100, Math.round((doneB / totalB) * 100)));
    if (barEl) barEl.value = pct;
    if (titleEl) {
      titleEl.textContent = tx(
        `Laster opp fil ${Math.min(libUploadState.doneFiles + 1, libUploadState.totalFiles)} av ${libUploadState.totalFiles} (${pct}%)`,
        `Uploading file ${Math.min(libUploadState.doneFiles + 1, libUploadState.totalFiles)} of ${libUploadState.totalFiles} (${pct}%)`
      );
    }
    if (subEl) {
      subEl.textContent = `${currentRelPath} • ${formatBytesHuman(doneB)} / ${formatBytesHuman(libUploadState.totalBytes)}`;
    }
  }

  async function uploadSingleLibraryItem(item, subfolder) {
    const CHUNK_SIZE = 4 * 1024 * 1024; // 4 MB binærblokker (0 tmpfs-press i Nginx/Flask)
    const file = item.file;
    const totalSize = file.size;
    if (totalSize <= 0) return;
    const totalChunks = Math.max(1, Math.ceil(totalSize / CHUNK_SIZE));
    const uploadId = randomUploadId();
    libUploadState.activeUploadId = uploadId;

    for (let idx = 0; idx < totalChunks; idx += 1) {
      if (libUploadState.abortRequested) {
        await apiRequest("/api/player/library/upload-abort", "POST", { upload_id: uploadId }).catch(() => {});
        throw new Error("__ABORTED__");
      }
      const offset = idx * CHUNK_SIZE;
      const slice = file.slice(offset, Math.min(totalSize, offset + CHUNK_SIZE));
      const ctrl = new AbortController();
      libUploadState.activeAbortCtrl = ctrl;

      const resp = await fetch("/api/player/library/upload-chunk", {
        method: "POST",
        credentials: "same-origin",
        signal: ctrl.signal,
        headers: {
          "Content-Type": "application/octet-stream",
          "X-CSRF-Token": csrfToken,
          "X-Upload-Id": uploadId,
          "X-Rel-Path": encodeURIComponent(item.relPath),
          "X-Subfolder": encodeURIComponent(subfolder || ""),
          "X-Chunk-Index": String(idx),
          "X-Total-Chunks": String(totalChunks),
          "X-Total-Size": String(totalSize),
          "X-Offset": String(offset),
        },
        body: slice,
      });
      const payload = await resp.json().catch(() => ({}));
      if (!resp.ok || payload.ok === false) {
        await apiRequest("/api/player/library/upload-abort", "POST", { upload_id: uploadId }).catch(() => {});
        throw new Error(payload.error || `HTTP ${resp.status}`);
      }
      updateLibUploadProgressUi(item.relPath, Math.min(totalSize, offset + slice.size));
    }
  }

  async function enqueueLibraryUploads(items) {
    const valid = (items || []).filter((it) => it && it.file && it.file.size > 0 && shouldAcceptLibraryFile(it.relPath, it.file.name));
    if (!valid.length) {
      showToast(
        tx(
          "Fant ingen støttede musikkfiler (FLAC, MP3, M4A, WAV, OGG, Opus, AIFF) i utvalget.",
          "No supported audio files (FLAC, MP3, M4A, WAV, OGG, Opus, AIFF) found in selection."
        ),
        true
      );
      return;
    }

    const subfolder = (document.getElementById("lib-upload-subfolder")?.value || "").trim();
    valid.forEach((it) => {
      libUploadState.queue.push({ ...it, subfolder });
      libUploadState.totalFiles += 1;
      libUploadState.totalBytes += it.file.size;
    });

    if (libUploadState.running) {
      showToast(tx(`La til ${valid.length} filer i pågående opplasting!`, `Added ${valid.length} files to active upload!`));
      return;
    }

    libUploadState.running = true;
    libUploadState.abortRequested = false;
    let uploadedCount = 0;
    let failedFirstMsg = "";

    try {
      while (libUploadState.queue.length > 0) {
        if (libUploadState.abortRequested) break;
        const nextItem = libUploadState.queue.shift();
        updateLibUploadProgressUi(nextItem.relPath, 0);
        try {
          await uploadSingleLibraryItem(nextItem, nextItem.subfolder);
          uploadedCount += 1;
        } catch (err) {
          if (err && (err.message === "__ABORTED__" || err.name === "AbortError" || libUploadState.abortRequested)) {
            if (libUploadState.activeUploadId) {
              await apiRequest("/api/player/library/upload-abort", "POST", { upload_id: libUploadState.activeUploadId }).catch(() => {});
            }
            break;
          }
          if (!failedFirstMsg) failedFirstMsg = err.message || "Opplastingsfeil";
          // Stopp resten dersom disken er full
          if (String(failedFirstMsg).includes("lagringsplass")) {
            libUploadState.queue.length = 0;
            break;
          }
        }
        libUploadState.doneFiles += 1;
        libUploadState.doneBytes += nextItem.file.size;
      }
    } finally {
      const wasAborted = libUploadState.abortRequested;
      libUploadState.running = false;
      libUploadState.abortRequested = false;
      libUploadState.activeAbortCtrl = null;
      libUploadState.activeUploadId = "";
      libUploadState.queue = [];
      libUploadState.doneFiles = 0;
      libUploadState.totalFiles = 0;
      libUploadState.doneBytes = 0;
      libUploadState.totalBytes = 0;
      updateLibUploadProgressUi("", 0);

      if (uploadedCount > 0) {
        const fin = await apiRequest("/api/player/library/upload-complete", "POST", {}).catch(() => null);
        if (fin && Array.isArray(fin.tracks)) {
          localLibraryAllTracks = fin.tracks;
          updateLibraryDiskBadge(fin.disk);
          renderLocalLibraryList(fin.tracks, fin.folders || []);
        } else {
          await loadLocalLibrary(document.getElementById("library-search")?.value?.trim() || "");
        }
        // Oppdater en gang til etter 2.2s når OwnTone har lest ferdig ID3/FLAC-taggene i bakgrunnen
        setTimeout(() => {
          if (activeMainView === "library") {
            loadLocalLibrary(document.getElementById("library-search")?.value?.trim() || "");
          }
        }, 2200);
      }

      if (wasAborted) {
        showToast(tx("Opplasting avbrutt.", "Upload cancelled."));
      } else if (failedFirstMsg) {
        showToast(
          uploadedCount > 0
            ? `${tx(`Lastet opp ${uploadedCount} filer, men fikk feil:`, `Uploaded ${uploadedCount} files, with error:`)} ${failedFirstMsg}`
            : failedFirstMsg,
          true
        );
      } else if (uploadedCount > 0) {
        showToast(
          tx(
            `Lastet opp ${uploadedCount} ${uploadedCount === 1 ? "fil" : "filer"} til musikkbiblioteket!`,
            `Uploaded ${uploadedCount} ${uploadedCount === 1 ? "file" : "files"} to the music library!`
          )
        );
      }
    }
  }

  // --- Filtrering av kanalliste ---
  function applyStationFilter() {
    const q = (document.getElementById("station-search")?.value || "").trim().toLowerCase();
    let visibleCount = 0;
    document.querySelectorAll(".station-row").forEach((row) => {
      const cat = row.getAttribute("data-category") || "";
      const hay = row.getAttribute("data-search") || "";
      const catOk = activeCategory === "all" || cat === activeCategory;
      const qOk = !q || hay.includes(q);
      if (catOk && qOk) {
        row.classList.remove("hidden");
        visibleCount += 1;
      } else {
        row.classList.add("hidden");
      }
    });
    const emptyMsg = document.getElementById("no-stations-match");
    if (emptyMsg) {
      emptyMsg.classList.toggle("hidden", visibleCount > 0);
    }
  }

  // --- Popovers (Høyttalere, Stemning & Lyd/Timer) og Admin-modaler (100 % DOM API, null innerHTML) ---
  function closeAllPopovers() {
    const spPop = document.getElementById("speakers-popover");
    const moodPop = document.getElementById("mood-popover");
    const sndPop = document.getElementById("sound-popover");
    const flPop = document.getElementById("fleet-popover");
    const qpPop = document.getElementById("quick-prefs-popover");
    const backdrop = document.getElementById("popover-backdrop");
    const spBtn = document.getElementById("toggle-speakers-popover-btn");
    const moodBtn = document.getElementById("toggle-mood-popover-btn");
    const sndBtn = document.getElementById("toggle-sound-popover-btn");
    const flBtn = document.getElementById("fleet-switcher-btn");
    const qpBtn = document.getElementById("toggle-quick-prefs-btn");
    spPop?.classList.add("hidden");
    moodPop?.classList.add("hidden");
    sndPop?.classList.add("hidden");
    flPop?.classList.add("hidden");
    qpPop?.classList.add("hidden");
    backdrop?.classList.add("hidden");
    spBtn?.setAttribute("aria-expanded", "false");
    moodBtn?.setAttribute("aria-expanded", "false");
    sndBtn?.setAttribute("aria-expanded", "false");
    flBtn?.setAttribute("aria-expanded", "false");
    qpBtn?.setAttribute("aria-expanded", "false");
    if (sndBtn) {
      sndBtn.className =
        "relative inline-flex h-9 w-9 items-center justify-center gap-1.5 rounded-full border border-white/10 bg-white/[0.07] text-[11px] font-extrabold text-zinc-100 transition hover:border-white/25 hover:bg-white/[0.14] focus:outline-none focus:ring-2 focus:ring-amber-400 lg:w-auto lg:px-3";
    }
    updateBottomSpeakersButton();
  }

  function togglePopover(popoverId) {
    const target = document.getElementById(popoverId);
    if (!target) return;
    const willOpen = target.classList.contains("hidden");
    closeAllPopovers();
    if (willOpen) {
      target.classList.remove("hidden");
      document.getElementById("popover-backdrop")?.classList.remove("hidden");
      if (popoverId === "speakers-popover") {
        document.getElementById("toggle-speakers-popover-btn")?.setAttribute("aria-expanded", "true");
        updateBottomSpeakersButton();
      } else if (popoverId === "mood-popover") {
        document.getElementById("toggle-mood-popover-btn")?.setAttribute("aria-expanded", "true");
      } else if (popoverId === "sound-popover") {
        const sndBtn = document.getElementById("toggle-sound-popover-btn");
        sndBtn?.setAttribute("aria-expanded", "true");
        if (sndBtn) {
          sndBtn.className =
            "relative inline-flex h-9 w-9 items-center justify-center gap-1.5 rounded-full border border-amber-300 bg-amber-400 text-[11px] font-black text-zinc-950 shadow-lg transition focus:outline-none focus:ring-2 focus:ring-amber-500 lg:w-auto lg:px-3";
        }
      } else if (popoverId === "fleet-popover") {
        document.getElementById("fleet-switcher-btn")?.setAttribute("aria-expanded", "true");
        loadFleetOverview(false);
      }
    }
  }

  function getNativeFullscreenElement() {
    return document.fullscreenElement || document.webkitFullscreenElement || null;
  }

  function requestNativeFullscreen() {
    const root = document.documentElement;
    const reqFn = root.requestFullscreen || root.webkitRequestFullscreen;
    if (typeof reqFn !== "function") return false;
    try {
      Promise.resolve(reqFn.call(root)).catch(() => {});
      return true;
    } catch (_err) {
      return false;
    }
  }

  function exitNativeFullscreen() {
    if (!getNativeFullscreenElement()) return;
    const exitFn = document.exitFullscreen || document.webkitExitFullscreen;
    if (typeof exitFn !== "function") return;
    try {
      Promise.resolve(exitFn.call(document)).catch(() => {});
    } catch (_err) {
      // Ignorer
    }
  }

  async function acquireScreenWakeLock() {
    if (!("wakeLock" in navigator) || fsWakeLock) return;
    try {
      fsWakeLock = await navigator.wakeLock.request("screen");
      fsWakeLock.addEventListener("release", () => {
        fsWakeLock = null;
      });
    } catch (_err) {
      fsWakeLock = null;
    }
  }

  function releaseScreenWakeLock() {
    if (!fsWakeLock) return;
    try {
      fsWakeLock.release().catch(() => {});
    } catch (_err) {
      // Ignorer
    }
    fsWakeLock = null;
  }

  function applyKioskShowcaseUi(active) {
    fsKioskActive = Boolean(active);
    const btn = document.getElementById("fs-native-fullscreen-btn");
    const lbl = document.getElementById("fs-native-fullscreen-label");
    const icEnter = document.getElementById("fs-icon-enter");
    const icExit = document.getElementById("fs-icon-exit");
    const artFrame = document.getElementById("fs-artwork-frame");
    const backdrop = document.getElementById("fs-backdrop-img");
    const bottomControls = document.getElementById("fs-bottom-controls");
    const transportRow = document.getElementById("fs-transport-row");

    if (btn) {
      btn.setAttribute("aria-pressed", fsKioskActive ? "true" : "false");
      const btnText = fsKioskActive ? tr("fs_exit_fullscreen_btn") : tr("fs_fullscreen_btn");
      btn.setAttribute("title", btnText);
      btn.setAttribute("data-i18n-title", fsKioskActive ? "fs_exit_fullscreen_btn" : "fs_fullscreen_btn");
      btn.className = fsKioskActive
        ? "inline-flex items-center gap-1.5 rounded-2xl border border-amber-400/60 bg-amber-500/20 px-3 py-2 text-xs font-extrabold text-amber-200 shadow-lg transition hover:bg-amber-500/30 focus:outline-none focus:ring-2 focus:ring-amber-500"
        : "inline-flex items-center gap-1.5 rounded-2xl border border-white/10 bg-white/[0.06] px-3 py-2 text-xs font-bold text-zinc-200 transition hover:border-amber-400/50 hover:bg-white/15 hover:text-white focus:outline-none focus:ring-2 focus:ring-amber-500";
      if (lbl) {
        lbl.setAttribute("data-i18n", fsKioskActive ? "fs_exit_fullscreen_btn" : "fs_fullscreen_btn");
        lbl.textContent = btnText;
      }
    }
    icEnter?.classList.toggle("hidden", fsKioskActive);
    icExit?.classList.toggle("hidden", !fsKioskActive);

    if (artFrame) {
      artFrame.className = fsKioskActive
        ? "relative flex h-72 w-72 items-center justify-center overflow-hidden rounded-[2.25rem] border border-white/20 bg-zinc-900 shadow-[0_36px_110px_rgba(0,0,0,0.92)] transition-all duration-500 sm:h-96 sm:w-96 md:h-[26rem] md:w-[26rem]"
        : "relative flex h-56 w-56 items-center justify-center overflow-hidden rounded-[2rem] border border-white/15 bg-zinc-900 shadow-[0_28px_80px_rgba(0,0,0,0.85)] transition-all duration-500 sm:h-72 sm:w-72 md:h-80 md:w-80";
    }
    if (backdrop) {
      backdrop.classList.toggle("opacity-20", !fsKioskActive);
      backdrop.classList.toggle("opacity-35", fsKioskActive);
    }
    bottomControls?.classList.toggle("hidden", fsKioskActive);
    transportRow?.classList.toggle("hidden", fsKioskActive);
    syncFullscreenFavoriteBtn();
    window.requestAnimationFrame(refreshAllMarquees);
  }

  function toggleKioskFullscreen() {
    closeAllPopovers();
    const nextState = !(fsKioskActive || Boolean(getNativeFullscreenElement()));
    if (nextState) {
      requestNativeFullscreen();
      acquireScreenWakeLock();
      applyKioskShowcaseUi(true);
    } else {
      exitNativeFullscreen();
      releaseScreenWakeLock();
      applyKioskShowcaseUi(false);
    }
  }

  function openFullscreenPlayer() {
    closeAllPopovers();
    const fsModal = document.getElementById("fullscreen-player-modal");
    if (fsModal) {
      fsModal.classList.remove("hidden");
      fsModal.classList.add("flex");
      document.body.classList.add("overflow-hidden");
      window.requestAnimationFrame(refreshAllMarquees);
    }
  }

  let marqueeResizeTimer = null;
  window.addEventListener("resize", () => {
    if (marqueeResizeTimer) clearTimeout(marqueeResizeTimer);
    marqueeResizeTimer = setTimeout(refreshAllMarquees, 120);
  });

  function closeFullscreenPlayer() {
    closeAllPopovers();
    exitNativeFullscreen();
    releaseScreenWakeLock();
    if (fsKioskActive) {
      applyKioskShowcaseUi(false);
    }
    const fsModal = document.getElementById("fullscreen-player-modal");
    if (fsModal) {
      fsModal.classList.add("hidden");
      fsModal.classList.remove("flex");
      document.body.classList.remove("overflow-hidden");
    }
  }

  function openModal(id) {
    closeAllPopovers();
    const m = document.getElementById(id);
    if (m) {
      m.classList.remove("hidden");
      m.classList.add("flex");
    }
  }

  function closeModal(id) {
    const m = document.getElementById(id);
    if (m) {
      m.classList.add("hidden");
      m.classList.remove("flex");
    }
  }

  function renderAdminAudioOutputs(outputs) {
    const wrap = document.getElementById("audio-outputs-list");
    if (!wrap) return;
    clearChildren(wrap);
    (outputs || []).forEach((out) => {
      const isPending = pendingAudioSinkId === out.id;
      const outLabel = trB(out.label || out.id);
      const btn = el(
        "button",
        isPending
          ? "flex items-center justify-between rounded-xl border border-amber-400/70 bg-amber-500/15 px-4 py-3 text-left"
          : out.active
            ? "flex items-center justify-between rounded-xl border border-amber-500 bg-amber-500/10 px-4 py-3 text-left"
            : "flex items-center justify-between rounded-xl border border-zinc-800 bg-zinc-900 px-4 py-3 text-left hover:border-zinc-700"
      );
      btn.type = "button";
      btn.disabled = Boolean(pendingAudioSinkId);
      const info = el("div", "min-w-0 pr-2");
      info.appendChild(el("p", "truncate text-xs font-bold text-zinc-100", outLabel));
      info.appendChild(
        el(
          "p",
          isPending ? "mt-0.5 text-[11px] font-semibold text-amber-300" : "mt-0.5 text-[11px] uppercase text-zinc-400",
          isPending ? tx("Bytter fysisk lydutgang...", "Switching physical audio output...") : out.type || "audio"
        )
      );
      btn.appendChild(info);

      if (isPending) {
        const pill = el("span", "inline-flex items-center gap-1.5 rounded-full bg-amber-500/25 px-2.5 py-0.5 text-[11px] font-extrabold text-amber-200");
        pill.appendChild(createSpinnerSvg("h-3 w-3 animate-spin text-amber-300"));
        pill.appendChild(el("span", "", tx("Bytter...", "Switching...")));
        btn.appendChild(pill);
      } else {
        btn.appendChild(
          el(
            "span",
            out.active
              ? "rounded-full bg-amber-500 px-2.5 py-0.5 text-[11px] font-extrabold text-zinc-950"
              : "rounded-full bg-zinc-800 px-2.5 py-0.5 text-[11px] text-zinc-400",
            out.active ? tx("Aktiv", "Active") : tx("Velg", "Select")
          )
        );
      }

      btn.addEventListener("click", async () => {
        if (pendingAudioSinkId) return;
        pendingAudioSinkId = out.id;
        renderAdminAudioOutputs(outputs);
        showProgressToast(tx(`Bytter lydutgang til «${outLabel}»...`, `Switching audio output to "${outLabel}"...`));
        try {
          const res = await apiRequest("/api/admin/output", "POST", { sink_id: out.id });
          pendingAudioSinkId = "";
          renderAdminAudioOutputs(res.audio_outputs);
          showToast(tx(`Byttet lydutgang til ${outLabel}`, `Switched audio output to ${outLabel}`));
        } catch (err) {
          pendingAudioSinkId = "";
          renderAdminAudioOutputs(outputs);
          showToast(err.message, true);
        }
      });
      wrap.appendChild(btn);
    });
  }

  let audioSyncBound = false;
  const audioSyncDragging = { trim: false, bt: false, hdmi: false };
  let audioSyncDebounceTimer = null;

  function bindAudioSyncControls() {
    if (audioSyncBound) return;
    const trimRange = document.getElementById("sync-trim-range");
    const btRange = document.getElementById("sync-bt-range");
    const hdmiRange = document.getElementById("sync-hdmi-range");
    const trimVal = document.getElementById("sync-trim-val");
    const btVal = document.getElementById("sync-bt-val");
    const hdmiVal = document.getElementById("sync-hdmi-val");
    const resetBtn = document.getElementById("audio-sync-reset-btn");
    if (!trimRange || !btRange || !hdmiRange) return;

    audioSyncBound = true;
    const sendSync = async (payload, silent = false) => {
      if (audioSyncDebounceTimer) {
        clearTimeout(audioSyncDebounceTimer);
        audioSyncDebounceTimer = null;
      }
      try {
        const res = await apiRequest("/api/player/audio-sync", "POST", payload);
        if (res.audio_sync) renderAudioSync(res.audio_sync);
        if (!silent) showToast(tx("Lydsynk oppdatert", "Audio sync updated"));
      } catch (err) {
        showToast(err.message, true);
      }
    };

    const scheduleSync = (payload) => {
      if (audioSyncDebounceTimer) clearTimeout(audioSyncDebounceTimer);
      audioSyncDebounceTimer = setTimeout(() => {
        audioSyncDebounceTimer = null;
        sendSync(payload, true);
      }, 260);
    };

    const wireSlider = (el, key, onDisplay, payloadFn) => {
      const startDrag = () => {
        audioSyncDragging[key] = true;
      };
      const endDrag = () => {
        audioSyncDragging[key] = false;
      };
      el.addEventListener("pointerdown", startDrag, { passive: true });
      el.addEventListener("touchstart", startDrag, { passive: true });
      el.addEventListener("pointerup", endDrag, { passive: true });
      el.addEventListener("pointercancel", endDrag, { passive: true });
      el.addEventListener("touchend", endDrag, { passive: true });
      el.addEventListener("touchcancel", endDrag, { passive: true });
      el.addEventListener("input", () => {
        onDisplay(Number(el.value));
        scheduleSync(payloadFn(Number(el.value)));
      });
      el.addEventListener("change", () => {
        endDrag();
        onDisplay(Number(el.value));
        sendSync(payloadFn(Number(el.value)), false);
      });
    };

    wireSlider(
      trimRange,
      "trim",
      (v) => {
        if (trimVal) trimVal.textContent = `${v > 0 ? "+" : ""}${v} ms`;
      },
      (v) => ({ airplay_trim_ms: v })
    );
    wireSlider(
      btRange,
      "bt",
      (v) => {
        if (btVal) btVal.textContent = `${v} ms`;
      },
      (v) => ({ bt_latency_ms: v })
    );
    wireSlider(
      hdmiRange,
      "hdmi",
      (v) => {
        if (hdmiVal) hdmiVal.textContent = `${v} ms`;
      },
      (v) => ({ hdmi_latency_ms: v })
    );
    if (resetBtn) {
      resetBtn.addEventListener("click", () => {
        audioSyncDragging.trim = false;
        audioSyncDragging.bt = false;
        audioSyncDragging.hdmi = false;
        sendSync({ reset: true }, false);
      });
    }

    document.querySelectorAll(".sync-trim-nudge").forEach((btn) => {
      btn.addEventListener("click", () => {
        const delta = Number(btn.getAttribute("data-sync-trim-delta") || 0);
        const cur = Number(trimRange.value || 0);
        const next = Math.max(-800, Math.min(800, cur + delta));
        trimRange.value = String(next);
        if (trimVal) trimVal.textContent = `${next > 0 ? "+" : ""}${next} ms`;
        sendSync({ airplay_trim_ms: next }, true);
      });
    });

    bindMicSyncControls();
  }

  const MIC_SYNC_GAIN_STORAGE_KEY = "midio_mic_sync_gain";
  let micSyncBound = false;
  let micSyncRunning = false;
  let micSyncAbortCtrl = null;
  let micSyncSelectedTarget = "hdmi";
  let micSyncGain = 4.0;
  let micSyncActiveGainNode = null;

  function loadMicSyncGain() {
    try {
      const raw = window.localStorage.getItem(MIC_SYNC_GAIN_STORAGE_KEY);
      const parsed = Number(raw);
      if (Number.isFinite(parsed) && parsed >= 1 && parsed <= 12) {
        return Math.round(parsed * 2) / 2;
      }
    } catch (_) {}
    return 4.0;
  }

  function formatMicSyncGain(val) {
    const clamped = Math.max(1, Math.min(12, Number(val) || 4));
    const db = Math.round(20 * Math.log10(clamped));
    return `+${db} dB (${clamped.toFixed(1)}×)`;
  }

  function applyMicSyncGain(val, persist) {
    const clamped = Math.max(1, Math.min(12, Math.round((Number(val) || 4) * 2) / 2));
    micSyncGain = clamped;
    const rangeEl = document.getElementById("mic-sync-gain-range");
    const valEl = document.getElementById("mic-sync-gain-value");
    if (rangeEl && Number(rangeEl.value) !== clamped) rangeEl.value = String(clamped);
    if (valEl) valEl.textContent = formatMicSyncGain(clamped);
    if (micSyncActiveGainNode) {
      try {
        micSyncActiveGainNode.gain.value = clamped;
      } catch (_) {}
    }
    if (persist) {
      try {
        window.localStorage.setItem(MIC_SYNC_GAIN_STORAGE_KEY, String(clamped));
      } catch (_) {}
    }
  }

  function getActiveSyncPathFlags() {
    const speakers = Array.isArray(lastKnownStatus?.airplay_speakers) ? lastKnownStatus.airplay_speakers : [];
    const selectedAirplay = speakers.filter((s) => s && s.selected && s.type === "AirPlay 2");
    const hasAirplay = selectedAirplay.length > 0;
    const hasHdmi = speakers.some((s) => s && s.selected && s.id === "local_hdmi");
    const hasBt = speakers.some((s) => s && s.selected && s.type === "Bluetooth");
    const hasLocalHdmiOption = speakers.some((s) => s && s.id === "local_hdmi");
    const selectedTotal = speakers.filter((s) => s && s.selected).length;
    return {
      hasAirplay,
      hasHdmi,
      hasBt,
      airplayCount: selectedAirplay.length,
      airplayNames: selectedAirplay.map((s) => String(s.name || "").trim()).filter(Boolean),
      hasLocalHdmiOption,
      selectedTotal,
    };
  }

  function updateMicSyncTargetButtons() {
    document.querySelectorAll(".mic-sync-target-btn").forEach((btn) => {
      const t = btn.getAttribute("data-mic-target");
      const active = t === micSyncSelectedTarget;
      btn.classList.toggle("border-emerald-400/50", active);
      btn.classList.toggle("bg-emerald-500/20", active);
      btn.classList.toggle("text-emerald-200", active);
      btn.classList.toggle("font-extrabold", active);
      btn.classList.toggle("border-white/10", !active);
      btn.classList.toggle("bg-white/[0.04]", !active);
      btn.classList.toggle("text-zinc-300", !active);
      btn.classList.toggle("font-bold", !active);
    });
  }

  function setMicSyncProgress(pct, text) {
    const bar = document.getElementById("mic-sync-progress");
    const pctEl = document.getElementById("mic-sync-pct");
    const stepEl = document.getElementById("mic-sync-step-text");
    const clamped = Math.max(0, Math.min(100, Math.round(pct)));
    if (bar) bar.value = clamped;
    if (pctEl) pctEl.textContent = `${clamped}%`;
    if (stepEl && text) stepEl.textContent = text;
  }

  function setMicSyncLevel(level, opts) {
    const bar = document.getElementById("mic-sync-level");
    const lbl = document.getElementById("mic-sync-level-label");
    const clamped = Math.max(0, Math.min(100, Math.round(level)));
    if (bar) bar.value = clamped;
    if (lbl) {
      if (opts && opts.clipping) {
        lbl.textContent = tx("For høyt (klipper)", "Too loud (clipping)");
      } else if (opts && opts.finalPeak) {
        lbl.textContent = tx(`Toppnivå: ${clamped} %`, `Peak level: ${clamped}%`);
      } else if (clamped >= 35) {
        lbl.textContent = tx(`Godt signal (${clamped} %)`, `Good signal (${clamped}%)`);
      } else if (clamped >= 15) {
        lbl.textContent = tx(`Svakt signal (${clamped} %)`, `Low signal (${clamped}%)`);
      } else {
        lbl.textContent = tx("Stille", "Quiet");
      }
    }
  }

  function showMicSyncResult(ok, title, detail) {
    const box = document.getElementById("mic-sync-result-box");
    const titleEl = document.getElementById("mic-sync-result-title");
    const detailEl = document.getElementById("mic-sync-result-detail");
    if (!box || !titleEl || !detailEl) return;
    box.classList.remove("hidden", "border-emerald-400/40", "border-rose-400/40", "border-white/10");
    box.classList.add(ok ? "border-emerald-400/40" : "border-rose-400/40");
    titleEl.className = ok ? "font-extrabold text-emerald-300" : "font-extrabold text-rose-300";
    titleEl.textContent = title;
    detailEl.textContent = detail;
  }

  function refreshMicSyncModalState() {
    const httpsWarn = document.getElementById("mic-sync-https-warn");
    const httpsLink = document.getElementById("mic-sync-https-link");
    const prereqBox = document.getElementById("mic-sync-prereq-box");
    const prereqTitle = document.getElementById("mic-sync-prereq-title");
    const prereqBody = document.getElementById("mic-sync-prereq-body");
    const tvBtNote = document.getElementById("mic-sync-tv-bt-note");
    const enableHdmiBtn = document.getElementById("mic-sync-enable-hdmi-btn");
    const targetBox = document.getElementById("mic-sync-target-box");
    const pairDesc = document.getElementById("mic-sync-pair-desc");
    const startBtn = document.getElementById("mic-sync-start-btn");
    const instrBox = document.getElementById("mic-sync-instructions");

    const hasMicApi = Boolean(
      window.isSecureContext && navigator.mediaDevices && typeof navigator.mediaDevices.getUserMedia === "function"
    );
    if (httpsWarn) httpsWarn.classList.toggle("hidden", hasMicApi);
    if (!hasMicApi && httpsLink) {
      const port = window.location.port === "8080" ? ":8443" : "";
      httpsLink.href = `https://${window.location.hostname}${port}${window.location.pathname}${window.location.search}`;
    }

    const {
      hasAirplay,
      hasHdmi,
      hasBt,
      airplayCount,
      airplayNames,
      hasLocalHdmiOption,
    } = getActiveSyncPathFlags();
    const activeCount = Number(hasAirplay) + Number(hasHdmi) + Number(hasBt);
    const isInboundBluetooth = String(lastKnownStatus?.source || "") === "bluetooth";

    if (targetBox) {
      targetBox.classList.toggle("hidden", !(hasAirplay && hasHdmi && hasBt));
    }
    if (hasAirplay && hasHdmi && !hasBt) micSyncSelectedTarget = "hdmi";
    else if (hasAirplay && hasBt && !hasHdmi) micSyncSelectedTarget = "bt";
    updateMicSyncTargetButtons();

    if (prereqBox) {
      if (activeCount < 2 && !micSyncRunning) {
        prereqBox.classList.remove("hidden");
        if (hasAirplay && airplayCount >= 2) {
          const namesTxt = airplayNames.slice(0, 4).join(", ");
          if (prereqTitle) {
            prereqTitle.textContent = tx(
              `AirPlay 2 (${airplayCount} rom) er allerede klokkesynkronisert`,
              `AirPlay 2 (${airplayCount} rooms) are already clock-synced`
            );
          }
          if (prereqBody) {
            prereqBody.textContent = tx(
              `Høyttalerne dine (${namesTxt}) synkroniseres automatisk på millisekundet via AirPlay 2-protokollen. Mikrofonsynk trengs kun når du spiller på Midios lokale TV (HDMI) eller en Bluetooth-høyttaler samtidig med AirPlay 2.`,
              `Your speakers (${namesTxt}) sync automatically via the AirPlay 2 clock. Microphone sync is only needed when playing on Midio's local TV (HDMI) or an outgoing Bluetooth speaker together with AirPlay 2.`
            );
          }
        } else if (hasAirplay) {
          if (prereqTitle) {
            prereqTitle.textContent = tx(
              "Kun én AirPlay 2-høyttaler er aktiv",
              "Only one AirPlay 2 speaker is active"
            );
          }
          if (prereqBody) {
            prereqBody.textContent = tx(
              "Slå på Midios lokale TV (HDMI) eller en Bluetooth-høyttaler samtidig med AirPlay 2 for å kalibrere lydsynk mellom dem.",
              "Enable Midio's local TV (HDMI) or a Bluetooth speaker together with AirPlay 2 to calibrate sync between them."
            );
          }
        } else {
          if (prereqTitle) {
            prereqTitle.textContent = tx(
              "Velg minst to ulike høyttalerutganger først",
              "Select at least two speaker outputs first"
            );
          }
          if (prereqBody) {
            prereqBody.textContent = tx(
              "Mikrofonsynk måler og utligner tidsavviket mellom TV (HDMI), AirPlay 2 og utgående Bluetooth-høyttaler når minst to av disse spiller samtidig.",
              "Microphone sync measures and aligns timing between TV (HDMI), AirPlay 2, and outgoing Bluetooth speakers when at least two are active together."
            );
          }
        }
        if (tvBtNote) tvBtNote.classList.toggle("hidden", !isInboundBluetooth || !hasAirplay);
        if (enableHdmiBtn) enableHdmiBtn.classList.toggle("hidden", !(hasAirplay && !hasHdmi && hasLocalHdmiOption));
        if (instrBox) instrBox.classList.add("hidden");
      } else {
        prereqBox.classList.add("hidden");
        if (instrBox && !micSyncRunning) instrBox.classList.remove("hidden");
      }
    }

    if (pairDesc) {
      if (activeCount < 2) {
        pairDesc.textContent =
          hasAirplay && airplayCount >= 2
            ? tx(
                "Kun AirPlay 2 er valgt – slå på TV (HDMI) eller Bluetooth-høyttaler for hybrid-synk.",
                "Only AirPlay 2 selected – enable TV (HDMI) or Bluetooth speaker for hybrid sync."
              )
            : tx(
                "Velg f.eks. TV (HDMI) + AirPlay 2 for å starte målingen.",
                "Select e.g. TV (HDMI) + AirPlay 2 to start measuring."
              );
      } else if (hasAirplay && hasHdmi && hasBt) {
        pairDesc.textContent = tx(
          "Velg TV (HDMI) eller Bluetooth for å kalibrere mot AirPlay 2.",
          "Choose TV (HDMI) or Bluetooth to calibrate against AirPlay 2."
        );
      } else if (hasAirplay && hasHdmi) {
        pairDesc.textContent = tx(
          "Kalibrerer TV (HDMI) ↔ AirPlay 2 automatisk.",
          "Automatically calibrating TV (HDMI) ↔ AirPlay 2."
        );
      } else if (hasAirplay && hasBt) {
        pairDesc.textContent = tx(
          "Kalibrerer Bluetooth ↔ AirPlay 2 automatisk.",
          "Automatically calibrating Bluetooth ↔ AirPlay 2."
        );
      } else {
        pairDesc.textContent = tx(
          "Kalibrerer TV (HDMI) ↔ Bluetooth automatisk.",
          "Automatically calibrating TV (HDMI) ↔ Bluetooth."
        );
      }
    }

    if (startBtn && !micSyncRunning) {
      // Ikke sett HTML disabled når modalen er inaktiv — da skjer det ingenting ved trykk!
      // Vis heller visuelt dempet knapp som gir umiddelbar og tydelig tilbakemelding ved trykk.
      const ready = hasMicApi && activeCount >= 2;
      startBtn.disabled = false;
      startBtn.setAttribute("aria-disabled", ready ? "false" : "true");
      startBtn.classList.toggle("opacity-50", !ready);
    }
  }

  function openMicSyncModal() {
    bindMicSyncControls();
    const modal = document.getElementById("mic-sync-modal");
    if (!modal) return;
    const popover = document.getElementById("speakers-popover");
    if (popover) popover.classList.add("hidden");

    const progBox = document.getElementById("mic-sync-progress-box");
    const resBox = document.getElementById("mic-sync-result-box");
    if (progBox && !micSyncRunning) progBox.classList.add("hidden");
    if (resBox && !micSyncRunning) resBox.classList.add("hidden");

    refreshMicSyncModalState();

    modal.classList.remove("hidden");
    modal.classList.add("flex");
  }

  async function abortAndCloseMicSyncModal() {
    if (micSyncRunning && micSyncAbortCtrl) {
      micSyncAbortCtrl.abort();
      try {
        await apiRequest("/api/player/audio-sync/calibrate/finish", "POST", { apply: false });
      } catch (_) {}
    }
    const modal = document.getElementById("mic-sync-modal");
    if (modal) {
      modal.classList.add("hidden");
      modal.classList.remove("flex");
    }
  }

  function sleepAbortable(ms, signal) {
    return new Promise((resolve, reject) => {
      if (signal && signal.aborted) {
        reject(new Error("ABORTED"));
        return;
      }
      const timer = setTimeout(() => {
        if (signal) signal.removeEventListener("abort", onAbort);
        resolve();
      }, ms);
      const onAbort = () => {
        clearTimeout(timer);
        reject(new Error("ABORTED"));
      };
      if (signal) signal.addEventListener("abort", onAbort, { once: true });
    });
  }

  async function runMicSyncCalibration() {
    if (micSyncRunning) return;

    const hasMicApi = Boolean(
      window.isSecureContext && navigator.mediaDevices && typeof navigator.mediaDevices.getUserMedia === "function"
    );
    if (!hasMicApi) {
      const httpsLink = document.getElementById("mic-sync-https-link");
      const httpsWarn = document.getElementById("mic-sync-https-warn");
      if (httpsWarn) {
        httpsWarn.classList.remove("hidden");
        httpsWarn.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }
      showToast(
        tx(
          "Mikrofontilgang krever sikker tilkobling (HTTPS). Åpner HTTPS-adresse...",
          "Microphone access requires HTTPS. Opening HTTPS address..."
        ),
        true
      );
      if (httpsLink && httpsLink.href && !httpsLink.href.endsWith("#")) {
        setTimeout(() => {
          window.location.href = httpsLink.href;
        }, 650);
      }
      return;
    }

    const { hasAirplay, hasHdmi, hasBt, airplayCount } = getActiveSyncPathFlags();
    const activeCount = Number(hasAirplay) + Number(hasHdmi) + Number(hasBt);
    if (activeCount < 2) {
      refreshMicSyncModalState();
      const prereqBox = document.getElementById("mic-sync-prereq-box");
      if (prereqBox) {
        prereqBox.classList.remove("hidden");
        prereqBox.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }
      showToast(
        hasAirplay && airplayCount >= 2
          ? tx(
              "AirPlay 2-høyttalerne dine er allerede synkronisert! Slå på TV (HDMI) eller en Bluetooth-høyttaler hvis du vil kalibrere dem mot AirPlay 2.",
              "Your AirPlay 2 speakers are already synced! Enable TV (HDMI) or a Bluetooth speaker to calibrate against AirPlay 2."
            )
          : tx(
              "Slå på minst to ulike høyttalertyper (f.eks. TV HDMI + AirPlay 2) først.",
              "Enable at least two speaker output types (e.g. TV HDMI + AirPlay 2) first."
            ),
        true
      );
      return;
    }

    if (!window.MidioMicSync) {
      showToast(tx("Mikrofonsynk-modul er ikke lastet.", "Mic sync module failed to load."), true);
      return;
    }

    const startBtn = document.getElementById("mic-sync-start-btn");
    const cancelBtn = document.getElementById("mic-sync-cancel-btn");
    const progBox = document.getElementById("mic-sync-progress-box");
    const resBox = document.getElementById("mic-sync-result-box");
    const instrBox = document.getElementById("mic-sync-instructions");

    micSyncRunning = true;
    micSyncAbortCtrl = new AbortController();
    const signal = micSyncAbortCtrl.signal;

    if (startBtn) startBtn.disabled = true;
    if (cancelBtn) cancelBtn.textContent = tx("Avbryt", "Cancel");
    if (progBox) progBox.classList.remove("hidden");
    if (resBox) resBox.classList.add("hidden");
    if (instrBox) instrBox.classList.add("hidden");
    setMicSyncLevel(0);
    setMicSyncProgress(5, tx("Ber om mikrofontilgang...", "Requesting microphone access..."));

    let mediaStream = null;
    let audioCtx = null;
    let mediaSource = null;
    let gainNode = null;
    let analyserNode = null;
    let meterSilentGain = null;
    let meterRafId = 0;
    let sessionPeakLevel = 0;
    let wasAborted = false;
    let sessionStarted = false;

    try {
      // VIKTIG for iOS Safari: getUserMedia + AudioContext må startes direkte i klikk-hendelsen
      mediaStream = await navigator.mediaDevices.getUserMedia({
        audio: {
          echoCancellation: false,
          noiseSuppression: false,
          autoGainControl: false,
          channelCount: 1,
        },
        video: false,
      });

      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      audioCtx = new AudioCtx();
      if (audioCtx.state === "suspended") {
        await audioCtx.resume();
      }
      mediaSource = audioCtx.createMediaStreamSource(mediaStream);
      gainNode = audioCtx.createGain();
      gainNode.gain.value = micSyncGain;
      micSyncActiveGainNode = gainNode;
      mediaSource.connect(gainNode);

      // Kontinuerlig live nivåmåler (også under oppvarming og mellom målesteg)
      analyserNode = audioCtx.createAnalyser();
      analyserNode.fftSize = 2048;
      meterSilentGain = audioCtx.createGain();
      meterSilentGain.gain.value = 0;
      gainNode.connect(analyserNode);
      analyserNode.connect(meterSilentGain);
      meterSilentGain.connect(audioCtx.destination);

      const meterFloatBuf = new Float32Array(analyserNode.fftSize);
      const meterByteBuf = new Uint8Array(analyserNode.fftSize);
      let meterHeldPct = 0;
      let meterLastPeakMs = 0;
      let meterLastFrameMs = performance.now();

      const tickMicMeter = () => {
        if (!analyserNode || !micSyncRunning) return;
        const now = performance.now();
        const dtSec = Math.max(0, Math.min(0.2, (now - meterLastFrameMs) / 1000));
        meterLastFrameMs = now;

        if (typeof analyserNode.getFloatTimeDomainData === "function") {
          analyserNode.getFloatTimeDomainData(meterFloatBuf);
        } else {
          analyserNode.getByteTimeDomainData(meterByteBuf);
          for (let i = 0; i < meterByteBuf.length; i++) {
            meterFloatBuf[i] = (meterByteBuf[i] - 128) / 128;
          }
        }

        const info = window.MidioMicSync.computeSignalLevel(meterFloatBuf, micSyncGain);
        if (info.pct > sessionPeakLevel) sessionPeakLevel = info.pct;
        if (info.pct >= meterHeldPct) {
          meterHeldPct = info.pct;
          meterLastPeakMs = now;
        } else if (now - meterLastPeakMs > 450) {
          meterHeldPct = Math.max(info.pct, meterHeldPct - dtSec * 38);
        }
        setMicSyncLevel(meterHeldPct, { clipping: info.clipping });
        meterRafId = window.requestAnimationFrame(tickMicMeter);
      };
      meterRafId = window.requestAnimationFrame(tickMicMeter);

      const { hasAirplay, hasHdmi, hasBt } = getActiveSyncPathFlags();
      const targetArg = hasAirplay && hasHdmi && hasBt ? micSyncSelectedTarget : "auto";

      setMicSyncProgress(12, tx("Starter kalibreringstoner på høyttalerne...", "Starting calibration tones on speakers..."));
      const startRes = await apiRequest("/api/player/audio-sync/calibrate/start", "POST", {
        target: targetArg,
      });
      if (!startRes || !startRes.ok || !startRes.session) {
        throw new Error(startRes?.error || tx("Kunne ikke starte mikrofonsynk.", "Could not start mic sync."));
      }
      sessionStarted = true;
      const sess = startRes.session;
      const chirpSpec = sess.chirp || {};
      const bounds =
        sess.reference === "airplay"
          ? { min: 0, max: 2000, anchorMs: Number(sess.base_delay_ms) || 730 }
          : { min: -350, max: 1450, anchorMs: Number(sess.base_delay_ms) || 0 };
      const offsets = window.MidioMicSync.pickCalibrationOffsets(sess.base_delay_ms, sess.reference);

      const measurements = [];
      const calcSettleMs = (dMs) => {
        const safeDelay = Math.max(0, Number(dMs) || 0);
        return Math.max(sess.reference === "airplay" ? 1150 : 750, safeDelay + 450);
      };

      // Steg 1: Sett første offset og vent til både OwnTone AirPlay 2 og pw-loopback delay-buffer er fulle
      await apiRequest("/api/player/audio-sync/calibrate/step", "POST", { delay_ms: offsets[0] });
      const warmupMs =
        sess.reference === "airplay" ? Math.max(4400, Math.max(0, offsets[0]) + 3400) : calcSettleMs(offsets[0]);
      setMicSyncProgress(
        20,
        tx("Venter på stabil lydstrøm fra høyttalerne...", "Waiting for stable audio stream from speakers...")
      );
      await sleepAbortable(warmupMs, signal);

      // Måling 1
      setMicSyncProgress(32, tx("Måling 1 av 2 – lytter etter begge høyttalerne...", "Measurement 1 of 2 – listening..."));
      const rec1 = await window.MidioMicSync.recordMicrophoneChunk(
        audioCtx,
        gainNode,
        3900,
        null,
        signal,
        { appliedGain: micSyncGain }
      );
      const m1 = window.MidioMicSync.analyzeRecordingGap(rec1.samples, rec1.sampleRate, chirpSpec);
      m1.delayMs = offsets[0];
      measurements.push(m1);

      // Måling 2 (vent til ny pw-loopback --delay buffer er 100 % fylt!)
      setMicSyncProgress(56, tx("Måling 2 av 2 – finner eksakt fortegn og avvik...", "Measurement 2 of 2 – resolving sign..."));
      await apiRequest("/api/player/audio-sync/calibrate/step", "POST", { delay_ms: offsets[1] });
      await sleepAbortable(calcSettleMs(offsets[1]), signal);
      const rec2 = await window.MidioMicSync.recordMicrophoneChunk(
        audioCtx,
        gainNode,
        3900,
        null,
        signal,
        { appliedGain: micSyncGain }
      );
      const m2 = window.MidioMicSync.analyzeRecordingGap(rec2.samples, rec2.sampleRate, chirpSpec);
      m2.delayMs = offsets[1];
      measurements.push(m2);

      let sol = window.MidioMicSync.solveOptimalDelay(measurements, bounds, chirpSpec);

      // Ekstra kontrollmåling (punkt 3) hvis ett punkt traff nær 0 eller spredningen var > 16 ms
      const needThird =
        (m1.ok || m2.ok) &&
        (!sol.ok || sol.residualMs > 16 || m1.singlePeak || m2.singlePeak) &&
        sol.reason !== "only_one_speaker";
      if (needThird) {
        setMicSyncProgress(74, tx("Ekstra kontrollmåling for høyere presisjon...", "Extra check measurement for accuracy..."));
        await apiRequest("/api/player/audio-sync/calibrate/step", "POST", { delay_ms: offsets[2] });
        await sleepAbortable(calcSettleMs(offsets[2]), signal);
        const rec3 = await window.MidioMicSync.recordMicrophoneChunk(
          audioCtx,
          gainNode,
          3900,
          null,
          signal,
          { appliedGain: micSyncGain }
        );
        const m3 = window.MidioMicSync.analyzeRecordingGap(rec3.samples, rec3.sampleRate, chirpSpec);
        m3.delayMs = offsets[2];
        measurements.push(m3);
        sol = window.MidioMicSync.solveOptimalDelay(measurements, bounds, chirpSpec);
      }

      if (!sol.ok) {
        const finFail = await apiRequest("/api/player/audio-sync/calibrate/finish", "POST", { apply: false });
        sessionStarted = false;
        if (finFail?.audio_sync) renderAudioSync(finFail.audio_sync);
        if (finFail?.status) renderStatus(finFail.status);

        const anySignal = measurements.some((m) => m.ok);
        let msgTitle = tx("Klarte ikke å beregne sikker synk", "Could not compute reliable sync");
        let msgDetail = tx(
          "Hold rommet rolig og prøv igjen.",
          "Keep the room quiet and try again."
        );
        if (!anySignal) {
          msgTitle = tx("Hørte ikke testtonene tydelig nok", "Test tones were too quiet");
          msgDetail = tx(
            "Skru opp mikrofonforsterkningen eller volumet på høyttalerne og flytt mobilen nærmere, så prøv på nytt.",
            "Increase microphone gain or speaker volume, move closer, and try again."
          );
        } else if (sol.reason === "only_one_speaker") {
          msgTitle = tx("Hørte bare én av høyttalerne", "Only heard one speaker");
          msgDetail = tx(
            "Sørg for at begge høyttalerne spiller med omtrent likt volum og hold mobilen midt mellom dem.",
            "Make sure both speakers play at similar volume and hold your phone between them."
          );
        } else if (sol.reason === "inconsistent") {
          msgDetail = tx(
            `Målingene sprikte for mye (${sol.residualMs} ms) pga. støy eller romklang. Prøv igjen fra midten mellom høyttalerne.`,
            `Measurements differed too much (${sol.residualMs} ms) due to noise/echo. Try again closer to the midpoint.`
          );
        }
        setMicSyncProgress(100, msgTitle);
        showMicSyncResult(false, msgTitle, msgDetail);
        return;
      }

      // Verifiseringssteg med den nyberegnede forsinkelsen (vent til pw-loopback delay-buffer er fylt!)
      setMicSyncProgress(88, tx("Verifiserer synkronisering...", "Verifying synchronization..."));
      await apiRequest("/api/player/audio-sync/calibrate/step", "POST", { delay_ms: sol.optimalDelayMs });
      await sleepAbortable(calcSettleMs(sol.optimalDelayMs), signal);
      const recVer = await window.MidioMicSync.recordMicrophoneChunk(
        audioCtx,
        gainNode,
        2600,
        null,
        signal,
        { appliedGain: micSyncGain }
      );
      const mVer = window.MidioMicSync.analyzeRecordingGap(recVer.samples, recVer.sampleRate, chirpSpec, {
        minSepMs: 12,
      });

      const finRes = await apiRequest("/api/player/audio-sync/calibrate/finish", "POST", {
        apply: true,
        measured_delay_ms: sol.optimalDelayMs,
      });
      sessionStarted = false;
      if (finRes?.audio_sync) renderAudioSync(finRes.audio_sync);
      if (finRes?.status) renderStatus(finRes.status);

      const verifiedTxt =
        mVer.ok && mVer.singlePeak
          ? tx("Verifisert: begge høyttalerne smeltet sammen til én skarp lydtopp!", "Verified: both speakers merged into a single sharp peak!")
          : mVer.ok
            ? tx(`Verifisert restavvik: ~${Math.round(mVer.gapMs)} ms.`, `Verified residual gap: ~${Math.round(mVer.gapMs)} ms.`)
            : tx("Lagret og aktivert umiddelbart.", "Saved and applied immediately.");
      const targetName = sess.target === "bt" ? "Bluetooth" : "TV (HDMI)";
      const refName = sess.reference === "airplay" ? "AirPlay 2" : "Bluetooth";

      setMicSyncProgress(100, tx("Synkronisert og lagret!", "Synced and saved!"));
      showMicSyncResult(
        true,
        tx(`${targetName} ↔ ${refName} er synkronisert!`, `${targetName} ↔ ${refName} synced!`),
        tx(
          `Ny kompensasjon: ${sol.optimalDelayMs} ms (målespredning ${sol.residualMs} ms). ${verifiedTxt}`,
          `New compensation: ${sol.optimalDelayMs} ms (spread ${sol.residualMs} ms). ${verifiedTxt}`
        )
      );
      showToast(tx("Lydsynk auto-kalibrert med mikrofon!", "Audio sync calibrated with microphone!"));
    } catch (err) {
      if (sessionStarted) {
        try {
          const finErr = await apiRequest("/api/player/audio-sync/calibrate/finish", "POST", { apply: false });
          if (finErr?.audio_sync) renderAudioSync(finErr.audio_sync);
          if (finErr?.status) renderStatus(finErr.status);
        } catch (_) {}
      }
      if (err && err.message === "ABORTED") {
        wasAborted = true;
        setMicSyncProgress(0, tx("Avbrutt", "Cancelled"));
      } else {
        const msg =
          err && (err.name === "NotAllowedError" || err.name === "PermissionDeniedError")
            ? tx(
                "Mikrofontilgang ble avslått. Tillat mikrofon for Midio i nettleseren/Safari og prøv igjen.",
                "Microphone permission denied. Allow microphone access for Midio and try again."
              )
            : err?.message || tx("Ukjent feil under mikrofonsynk.", "Unknown error during mic sync.");
        showMicSyncResult(false, tx("Kunne ikke fullføre mikrofonsynk", "Mic sync failed"), msg);
      }
    } finally {
      micSyncRunning = false;
      micSyncAbortCtrl = null;
      micSyncActiveGainNode = null;
      if (meterRafId) {
        window.cancelAnimationFrame(meterRafId);
        meterRafId = 0;
      }
      if (analyserNode) {
        try {
          analyserNode.disconnect();
        } catch (_) {}
      }
      if (meterSilentGain) {
        try {
          meterSilentGain.disconnect();
        } catch (_) {}
      }
      if (gainNode) {
        try {
          gainNode.disconnect();
        } catch (_) {}
      }
      if (mediaSource) {
        try {
          mediaSource.disconnect();
        } catch (_) {}
      }
      if (mediaStream) {
        mediaStream.getTracks().forEach((t) => {
          try {
            t.stop();
          } catch (_) {}
        });
      }
      if (audioCtx) {
        try {
          await audioCtx.close();
        } catch (_) {}
      }
      if (wasAborted || sessionPeakLevel <= 0) {
        setMicSyncLevel(0);
      } else {
        setMicSyncLevel(sessionPeakLevel, { finalPeak: true });
      }
      if (startBtn) {
        refreshMicSyncModalState();
      }
      if (cancelBtn) cancelBtn.textContent = tx("Lukk", "Close");
    }
  }

  function bindMicSyncControls() {
    if (micSyncBound) return;
    const modal = document.getElementById("mic-sync-modal");
    if (!modal) return;
    micSyncBound = true;

    const openSpeakersBtn = document.getElementById("open-mic-sync-from-speakers-btn");
    const openAdminBtn = document.getElementById("open-mic-sync-from-admin-btn");
    const closeBtn = document.getElementById("mic-sync-close-btn");
    const cancelBtn = document.getElementById("mic-sync-cancel-btn");
    const startBtn = document.getElementById("mic-sync-start-btn");
    const gainRange = document.getElementById("mic-sync-gain-range");
    const enableHdmiBtn = document.getElementById("mic-sync-enable-hdmi-btn");
    const chooseSpeakersBtn = document.getElementById("mic-sync-open-speakers-btn");

    applyMicSyncGain(loadMicSyncGain(), false);
    if (gainRange) {
      gainRange.addEventListener("input", () => {
        applyMicSyncGain(Number(gainRange.value), true);
      });
    }

    if (openSpeakersBtn) openSpeakersBtn.addEventListener("click", openMicSyncModal);
    if (openAdminBtn) openAdminBtn.addEventListener("click", openMicSyncModal);
    if (closeBtn) closeBtn.addEventListener("click", abortAndCloseMicSyncModal);
    if (cancelBtn) cancelBtn.addEventListener("click", abortAndCloseMicSyncModal);
    if (startBtn) startBtn.addEventListener("click", runMicSyncCalibration);

    if (enableHdmiBtn) {
      enableHdmiBtn.addEventListener("click", async () => {
        enableHdmiBtn.disabled = true;
        try {
          const res = await apiRequest("/api/player/speakers", "POST", {
            speaker_id: "local_hdmi",
            selected: true,
          });
          lastSpeakersSignature = "";
          lastThemeRoomsSignature = "";
          if (res?.status) renderStatus(res.status);
          refreshMicSyncModalState();
          showToast(
            tx(
              "TV (HDMI) aktivert sammen med AirPlay 2 – klar til mikrofonsynk!",
              "TV (HDMI) enabled with AirPlay 2 – ready for mic sync!"
            )
          );
        } catch (err) {
          showToast(err?.message || tx("Kunne ikke aktivere TV (HDMI).", "Could not enable TV (HDMI)."), true);
        } finally {
          enableHdmiBtn.disabled = false;
        }
      });
    }

    if (chooseSpeakersBtn) {
      chooseSpeakersBtn.addEventListener("click", async () => {
        await abortAndCloseMicSyncModal();
        const adminModal = document.getElementById("admin-modal");
        if (adminModal && !adminModal.classList.contains("hidden")) {
          adminModal.classList.add("hidden");
          adminModal.classList.remove("flex");
        }
        togglePopover("speakers-popover");
      });
    }

    modal.addEventListener("click", (ev) => {
      if (ev.target === modal && !micSyncRunning) {
        abortAndCloseMicSyncModal();
      }
    });

    document.querySelectorAll(".mic-sync-target-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (micSyncRunning) return;
        micSyncSelectedTarget = btn.getAttribute("data-mic-target") === "bt" ? "bt" : "hdmi";
        updateMicSyncTargetButtons();
      });
    });
  }

  function renderAudioSync(sync) {
    bindAudioSyncControls();
    if (!sync) return;
    const trimRange = document.getElementById("sync-trim-range");
    const btRange = document.getElementById("sync-bt-range");
    const hdmiRange = document.getElementById("sync-hdmi-range");
    const trimVal = document.getElementById("sync-trim-val");
    const btVal = document.getElementById("sync-bt-val");
    const hdmiVal = document.getElementById("sync-hdmi-val");
    const summary = document.getElementById("audio-sync-active-summary");

    const curTrim = Number(sync.airplay_trim_ms || 0);
    if (trimRange && !audioSyncDragging.trim && document.activeElement !== trimRange) {
      trimRange.value = String(curTrim);
    }
    if (btRange && !audioSyncDragging.bt && document.activeElement !== btRange && sync.bt_latency_ms != null) {
      btRange.value = String(sync.bt_latency_ms);
    }
    if (hdmiRange && !audioSyncDragging.hdmi && document.activeElement !== hdmiRange && sync.hdmi_latency_ms != null) {
      hdmiRange.value = String(sync.hdmi_latency_ms);
    }
    if (trimVal && !audioSyncDragging.trim) trimVal.textContent = `${curTrim > 0 ? "+" : ""}${curTrim} ms`;
    if (btVal && !audioSyncDragging.bt && sync.bt_latency_ms != null) btVal.textContent = `${sync.bt_latency_ms} ms`;
    if (hdmiVal && !audioSyncDragging.hdmi && sync.hdmi_latency_ms != null) hdmiVal.textContent = `${sync.hdmi_latency_ms} ms`;
    if (summary) {
      const hd = Number(sync.active_hdmi_delay_ms || 0);
      const bd = Number(sync.active_bt_delay_ms || 0);
      if (sync.mode === "owntone_master") {
        const parts = [];
        if (hd > 0) parts.push(`HDMI +${hd} ms`);
        if (bd > 0) parts.push(`BT +${bd} ms`);
        const detail = parts.length ? parts.join(", ") : `trim ${curTrim > 0 ? "+" : ""}${curTrim} ms`;
        summary.textContent = tx(
          `OwnTone Master-synk aktiv (${detail})`,
          `OwnTone Master Sync active (${detail})`
        );
      } else if (hd > 0 || bd > 0) {
        summary.textContent = tx(
          `Aktiv lokal synk-kompensasjon: HDMI +${hd} ms, Bluetooth +${bd} ms`,
          `Active local sync delay: HDMI +${hd} ms, Bluetooth +${bd} ms`
        );
      } else {
        summary.textContent = tx(
          "Ingen ekstra forsinkelse aktiv (kun én lydsti i bruk).",
          "No extra delay active (single audio path in use)."
        );
      }
    }
  }

  function renderAdminBluetooth(bt) {
    const statusText = document.getElementById("bt-pair-status");
    const startBtn = document.getElementById("bt-start-pair-btn");
    const stopBtn = document.getElementById("bt-stop-pair-btn");
    const list = document.getElementById("bt-devices-list");

    const active = Boolean(bt && bt.pairing_active);
    if (statusText) {
      statusText.textContent = active
        ? tx(
            `Synlig for ny Bluetooth-paring nå (${bt.pairing_remaining_sec} sek gjenstår)`,
            `Discoverable for new Bluetooth pairing now (${bt.pairing_remaining_sec}s remaining)`
          )
        : tx(
            "Paringsmodus er låst (kun allerede parede enheter kan spille).",
            "Pairing mode is locked (only previously paired devices can connect)."
          );
    }
    if (startBtn && stopBtn) {
      startBtn.classList.toggle("hidden", active);
      stopBtn.classList.toggle("hidden", !active);
    }

    if (!list) return;
    clearChildren(list);
    const devices = (bt && bt.devices) || [];
    if (!devices.length) {
      list.appendChild(
        el("p", "text-xs text-zinc-500", tx("Ingen parede Bluetooth-enheter registrert ennå.", "No paired Bluetooth devices registered yet."))
      );
      return;
    }
    devices.forEach((dev) => {
      const row = el("div", "flex items-center justify-between rounded-xl border border-zinc-800 bg-zinc-900 px-3.5 py-2.5");
      const left = el("div");
      left.appendChild(el("p", "text-xs font-bold text-zinc-100", dev.name || dev.mac));
      left.appendChild(
        el(
          "p",
          dev.connected ? "text-[11px] text-emerald-400" : "text-[11px] text-zinc-400",
          `${dev.mac} • ${dev.connected ? tx("Tilkoblet", "Connected") : tx("Frakoblet", "Disconnected")}`
        )
      );
      const rmBtn = el(
        "button",
        "rounded-lg border border-zinc-700 px-2.5 py-1 text-xs font-semibold text-red-300 hover:bg-red-500/10",
        tx("Fjern", "Remove")
      );
      rmBtn.type = "button";
      rmBtn.addEventListener("click", async () => {
        try {
          const res = await apiRequest("/api/admin/bluetooth/remove", "POST", { mac: dev.mac });
          renderAdminBluetooth(res.bluetooth);
          showToast(tx("Bluetooth-enhet fjernet.", "Bluetooth device removed."));
        } catch (err) {
          showToast(err.message, true);
        }
      });
      row.appendChild(left);
      row.appendChild(rmBtn);
      list.appendChild(row);
    });
  }

  function renderAdminCecAndKnob(cec, knob) {
    const cecBadge = document.getElementById("cec-status-badge");
    const cecInfo = document.getElementById("cec-last-key-info");
    const cecAutoCb = document.getElementById("cec-autowake-cb");
    const cecRemoteCb = document.getElementById("cec-remote-cb");
    const cecVolCb = document.getElementById("cec-volsync-cb");
    if (cecBadge && cec) {
      if (cec.listening) {
        const lastKeyTxt = cec.last_key ? ` · ${cec.last_key}` : "";
        cecBadge.textContent = `${tx("CEC Fjernkontroll aktiv", "CEC Remote active")}${lastKeyTxt}`;
        cecBadge.className = "rounded-full border border-emerald-400/50 bg-emerald-500/20 px-2.5 py-0.5 text-[11px] font-extrabold text-emerald-300";
      } else {
        cecBadge.textContent = cec.available ? tx("CEC klar", "CEC ready") : tx("CEC (ingen adapter)", "CEC (no adapter)");
        cecBadge.className = "rounded-full border border-white/10 bg-white/[0.05] px-2.5 py-0.5 text-[11px] font-bold text-zinc-300";
      }
    }
    if (cecInfo && cec) {
      const devTxt = cec.device || "/dev/cec0";
      const paTxt = cec.physical_address && cec.physical_address !== "f.f.f.f" ? ` · HDMI PA ${cec.physical_address}` : "";
      const cntTxt = cec.events_received ? ` · ${cec.events_received} ${tx("trykk", "presses")} (${cec.last_key})` : "";
      cecInfo.textContent = `${devTxt}${paTxt}${cntTxt}`;
      cecInfo.classList.toggle("hidden", !cec.available && !cec.supported);
    }
    if (cecAutoCb && cec && cec.auto_wake != null) {
      cecAutoCb.checked = Boolean(cec.auto_wake);
    }
    if (cecRemoteCb && cec && cec.remote_enabled != null) {
      cecRemoteCb.checked = Boolean(cec.remote_enabled);
    }
    if (cecVolCb && cec && cec.volume_sync != null) {
      cecVolCb.checked = Boolean(cec.volume_sync);
    }

    const knobBadge = document.getElementById("knob-status-text");
    const usbCb = document.getElementById("knob-usb-cb");
    const gpioCb = document.getElementById("knob-gpio-cb");
    const pinClk = document.getElementById("knob-pin-clk");
    const pinDt = document.getElementById("knob-pin-dt");
    const pinSw = document.getElementById("knob-pin-sw");

    if (knob) {
      if (usbCb) usbCb.checked = Boolean(knob.usb_hid_enabled);
      if (gpioCb) gpioCb.checked = Boolean(knob.gpio_enabled);
      if (pinClk && knob.pin_clk) pinClk.value = String(knob.pin_clk);
      if (pinDt && knob.pin_dt) pinDt.value = String(knob.pin_dt);
      if (pinSw && knob.pin_sw) pinSw.value = String(knob.pin_sw);
      if (knobBadge) {
        const devs = Array.isArray(knob.detected_input_devices) ? knob.detected_input_devices : [];
        if (devs.length > 0) {
          knobBadge.textContent = tx(`${devs.length} HID-enhet aktiv`, `${devs.length} HID device active`);
          knobBadge.className = "rounded-full border border-emerald-400/50 bg-emerald-500/20 px-2.5 py-0.5 text-[11px] font-extrabold text-emerald-300";
        } else if (knob.gpio_enabled && knob.gpiomon_available) {
          knobBadge.textContent = tx("GPIO Encoder aktiv", "GPIO Encoder active");
          knobBadge.className = "rounded-full border border-emerald-400/50 bg-emerald-500/20 px-2.5 py-0.5 text-[11px] font-extrabold text-emerald-300";
        } else {
          knobBadge.textContent = knob.usb_hid_enabled ? tx("Lytter etter USB/BT-hjul", "Listening for USB/BT dial") : tx("Av", "Off");
          knobBadge.className = "rounded-full border border-white/10 bg-white/[0.05] px-2.5 py-0.5 text-[11px] font-semibold text-zinc-300";
        }
      }
    }
  }

  function renderAdminAlarms(alarms, stations, roomPresets) {
    const select = document.getElementById("alarm-station");
    if (select) {
      clearChildren(select);
      (stations || []).forEach((st) => {
        const opt = el("option", "", st.name);
        opt.value = String(st.id);
        select.appendChild(opt);
      });
    }

    const presetSelect = document.getElementById("alarm-room-preset");
    if (presetSelect) {
      clearChildren(presetSelect);
      const localOpt = el("option", "", tx("Kun lokal Pi", "Local Pi only"));
      localOpt.value = "";
      presetSelect.appendChild(localOpt);
      (roomPresets || []).forEach((rp) => {
        const opt = el("option", "", `${tx("Rom-scene", "Room scene")}: ${rp.name}`);
        opt.value = String(rp.id);
        presetSelect.appendChild(opt);
      });
    }

    const list = document.getElementById("alarms-list");
    if (!list) return;
    clearChildren(list);
    if (!alarms || !alarms.length) {
      list.appendChild(el("p", "text-xs text-zinc-500", tx("Ingen alarmer opprettet ennå.", "No alarms created yet.")));
      return;
    }

    alarms.forEach((al) => {
      const row = el("div", "flex flex-wrap items-center justify-between gap-3 rounded-xl border border-zinc-800 bg-zinc-900 px-4 py-3");
      const left = el("div");
      const titleLine = el("div", "flex flex-wrap items-center gap-2");
      titleLine.appendChild(el("span", "font-mono text-base font-extrabold text-amber-400", al.alarm_time));
      titleLine.appendChild(el("span", "text-xs font-bold text-zinc-100", al.label));
      if (al.room_preset_name) {
        titleLine.appendChild(
          el(
            "span",
            "rounded-full border border-amber-400/40 bg-amber-500/15 px-2 py-0.5 text-[10px] font-extrabold text-amber-300",
            `${tx("Rom", "Room")}: ${al.room_preset_name}`
          )
        );
      }
      left.appendChild(titleLine);
      left.appendChild(
        el(
          "p",
          "mt-0.5 text-xs text-zinc-400",
          `${al.station_name} • ${formatDaysBitmask(al.days_bitmask)} • ${tx("Volum", "Volume")} ${al.target_volume}% (fade ${al.fade_in_sec}s)`
        )
      );

      const actions = el("div", "flex flex-wrap items-center gap-1.5");

      const toggleBtn = el(
        "button",
        al.is_enabled
          ? "rounded-lg bg-emerald-500/20 px-2.5 py-1 text-xs font-bold text-emerald-300"
          : "rounded-lg bg-zinc-800 px-2.5 py-1 text-xs font-semibold text-zinc-400",
        al.is_enabled ? tx("På", "On") : tx("Av", "Off")
      );
      toggleBtn.type = "button";
      toggleBtn.addEventListener("click", async () => {
        try {
          await apiRequest(`/api/admin/alarms/${al.id}/toggle`, "POST", { is_enabled: !al.is_enabled });
          await loadAdminOverview();
        } catch (err) {
          showToast(err.message, true);
        }
      });

      const testBtn = el(
        "button",
        "rounded-lg border border-zinc-700 px-2.5 py-1 text-xs font-semibold text-zinc-200 hover:bg-zinc-800",
        tx("Test radio", "Test radio")
      );
      testBtn.type = "button";
      testBtn.addEventListener("click", async () => {
        try {
          const res = await apiRequest(`/api/admin/alarms/${al.id}/test`, "POST", { force_fallback: false });
          renderStatus(res.status);
          showToast(tx("Tester vekkerklokke med fade-in...", "Testing alarm clock with fade-in..."));
        } catch (err) {
          showToast(err.message, true);
        }
      });

      const fbBtn = el(
        "button",
        "rounded-lg border border-zinc-700 px-2.5 py-1 text-xs font-semibold text-amber-300 hover:bg-zinc-800",
        tx("Test fallback", "Test fallback")
      );
      fbBtn.type = "button";
      fbBtn.addEventListener("click", async () => {
        try {
          const res = await apiRequest(`/api/admin/alarms/${al.id}/test`, "POST", { force_fallback: true });
          renderStatus(res.status);
          showToast(tx("Tester innebygd lokal vekketone...", "Testing built-in offline wake-up tone..."));
        } catch (err) {
          showToast(err.message, true);
        }
      });

      const delBtn = el(
        "button",
        "rounded-lg border border-zinc-700 px-2.5 py-1 text-xs font-semibold text-red-300 hover:bg-red-500/10",
        tx("Slett", "Delete")
      );
      delBtn.type = "button";
      delBtn.addEventListener("click", async () => {
        try {
          await apiRequest(`/api/admin/alarms/${al.id}`, "DELETE");
          await loadAdminOverview();
          showToast(tx("Vekkerklokke slettet.", "Alarm deleted."));
        } catch (err) {
          showToast(err.message, true);
        }
      });

      actions.appendChild(toggleBtn);
      actions.appendChild(testBtn);
      actions.appendChild(fbBtn);
      actions.appendChild(delBtn);
      row.appendChild(left);
      row.appendChild(actions);
      list.appendChild(row);
    });
  }

  function renderAdminPodcasts(feeds) {
    const list = document.getElementById("admin-podcasts-list");
    if (!list) return;
    clearChildren(list);
    (feeds || []).forEach((pf) => {
      const row = el("div", "flex items-center justify-between gap-2 rounded-xl border border-zinc-800 bg-zinc-900 px-3 py-1.5");
      const left = el("div", "min-w-0 flex-1");
      left.appendChild(el("p", "truncate text-xs font-bold text-zinc-100", `${pf.title} (${pf.feed_type.toUpperCase()})`));
      const rmBtn = el(
        "button",
        "rounded-lg border border-zinc-700 px-2 py-0.5 text-[11px] text-red-300 hover:bg-red-500/10",
        tx("Fjern", "Remove")
      );
      rmBtn.type = "button";
      rmBtn.addEventListener("click", async () => {
        try {
          await apiRequest(`/api/admin/podcasts/${pf.id}`, "DELETE");
          await loadAdminOverview();
          if (activeMainView === "podcasts") await loadPodcastsOverview();
          showToast(tx("Podkast fjernet.", "Podcast removed."));
        } catch (err) {
          showToast(err.message, true);
        }
      });
      row.appendChild(left);
      row.appendChild(rmBtn);
      list.appendChild(row);
    });
  }

  function renderAdminStations(stations) {
    const list = document.getElementById("admin-stations-list");
    if (!list) return;
    clearChildren(list);
    (stations || []).forEach((st) => {
      const row = el("div", "flex flex-wrap items-center justify-between gap-2 rounded-xl border border-zinc-800 bg-zinc-900 px-3.5 py-2");
      const left = el("div", "min-w-0 flex-1");
      left.appendChild(el("p", "truncate text-xs font-bold text-zinc-100", st.name));
      left.appendChild(el("p", "truncate text-[11px] text-zinc-400", `${st.category.toUpperCase()} • ${st.region}`));

      const right = el("div", "flex shrink-0 items-center gap-1.5");
      const favBtn = el(
        "button",
        st.is_favorite
          ? "rounded-lg border border-amber-400/50 bg-amber-500/20 px-2.5 py-1 text-xs font-extrabold text-amber-300 hover:bg-amber-500/30"
          : "rounded-lg border border-zinc-700 bg-zinc-800/70 px-2.5 py-1 text-xs font-semibold text-zinc-300 hover:border-amber-400/40 hover:text-white",
        st.is_favorite ? tx("★ Fjern som favoritt", "★ Unpin favorite") : tx("☆ Legg i favoritter", "☆ Pin favorite")
      );
      favBtn.type = "button";
      favBtn.addEventListener("click", async () => {
        const res = await toggleStationFavorite(st.slug, !st.is_favorite);
        if (res) await loadAdminOverview();
      });
      right.appendChild(favBtn);

      // Standardkanaler er beskyttet mot utilsiktet sletting – kun importerte/egne kanaler har sletteknapp
      if (st.source && st.source !== "curated") {
        const delBtn = el(
          "button",
          "rounded-lg border border-rose-500/30 px-2.5 py-1 text-xs font-semibold text-rose-300 hover:bg-rose-500/15",
          tx("Slett egen kanal", "Delete custom")
        );
        delBtn.type = "button";
        delBtn.addEventListener("click", async () => {
          if (
            !window.confirm(
              tx(
                `Vil du slette den egendefinerte kanalen «${st.name}» permanent fra katalogen?`,
                `Permanently delete custom station "${st.name}" from the catalog?`
              )
            )
          ) {
            return;
          }
          try {
            await apiRequest(`/api/admin/stations/${st.id}`, "DELETE");
            await loadAdminOverview();
            showToast(tx(`Slettet kanalen «${st.name}».`, `Deleted station "${st.name}".`));
          } catch (err) {
            showToast(err.message, true);
          }
        });
        right.appendChild(delBtn);
      } else {
        right.appendChild(
          el(
            "span",
            "rounded-lg border border-white/[0.06] bg-black/30 px-2 py-1 text-[10px] font-semibold text-zinc-500",
            tx("Standard", "Built-in")
          )
        );
      }

      row.appendChild(left);
      row.appendChild(right);
      list.appendChild(row);
    });
  }

  function renderAdminHardwareReport(hw) {
    const badge = document.getElementById("hw-profile-badge");
    const summary = document.getElementById("hw-model-summary");
    const grid = document.getElementById("hw-checks-grid");
    if (!hw || !grid) return;

    if (badge) {
      badge.textContent = trB(hw.profile_label) || (hw.compatible ? tx("Kompatibel", "Compatible") : tx("Avvik", "Warning"));
      badge.className = hw.compatible
        ? "rounded-full border border-emerald-400/45 bg-emerald-500/15 px-2.5 py-0.5 text-[10px] font-extrabold text-emerald-300"
        : "rounded-full border border-rose-400/45 bg-rose-500/15 px-2.5 py-0.5 text-[10px] font-extrabold text-rose-300";
    }
    if (summary) {
      const tempPart = hw.cpu_temp_c ? ` • ${hw.cpu_temp_c} °C` : "";
      const coresWord = tx("kjerner", "cores");
      summary.textContent = `${hw.model || "Linux"} • ${hw.arch || ""} (${hw.cores || 1} ${coresWord}) • ${hw.ram_total_mb || 0} MB RAM${tempPart}`;
    }

    clearChildren(grid);
    (hw.checks || []).forEach((chk) => {
      const box = el(
        "div",
        "flex items-start gap-2.5 rounded-xl border border-white/[0.06] bg-zinc-900/90 px-3 py-2"
      );
      const dotColor =
        chk.status === "ok"
          ? "mt-1 h-2 w-2 shrink-0 rounded-full bg-emerald-400"
          : chk.status === "warn"
            ? "mt-1 h-2 w-2 shrink-0 rounded-full bg-amber-400"
            : "mt-1 h-2 w-2 shrink-0 rounded-full bg-rose-400";
      box.appendChild(el("span", dotColor));
      const txt = el("div", "min-w-0 flex-1");
      txt.appendChild(el("p", "text-xs font-bold text-zinc-100", trB(chk.name)));
      txt.appendChild(el("p", "text-[11px] text-zinc-400", trB(chk.detail)));
      box.appendChild(txt);
      grid.appendChild(box);
    });
  }

  function renderAdminUpdater(upd) {
    if (!upd) return;
    const badge = document.getElementById("upd-status-badge");
    const tabDot = document.getElementById("update-tab-dot");
    const instSha = document.getElementById("upd-installed-sha");
    const latSha = document.getElementById("upd-latest-sha");
    const latMsg = document.getElementById("upd-latest-msg");
    const progBox = document.getElementById("upd-progress-box");
    const progMsg = document.getElementById("upd-progress-msg");
    const progPct = document.getElementById("upd-progress-pct");
    const progBar = document.getElementById("upd-progress-bar");
    const logTail = document.getElementById("upd-log-tail");
    const autoCb = document.getElementById("upd-auto-cb");
    const runBtn = document.getElementById("btn-run-update");
    const checkBtn = document.getElementById("btn-check-update");
    const changelogWrap = document.getElementById("upd-changelog-list");

    const prog = upd.progress || {};
    const isRunning = Boolean(prog.running);
    const hasUpdate = Boolean(upd.update_available);

    if (tabDot) tabDot.classList.toggle("hidden", !hasUpdate);
    const rawInstalledSha = upd.installed_sha || "lokal";
    if (instSha) instSha.textContent = rawInstalledSha === "lokal" ? tx("lokal", "local") : rawInstalledSha;
    if (latSha) latSha.textContent = upd.latest_sha ? `${upd.latest_sha}${upd.latest_date ? " • " + upd.latest_date : ""}` : "---";
    if (latMsg) latMsg.textContent = upd.latest_message || trB(upd.check_error) || "";
    if (autoCb) autoCb.checked = Boolean(upd.auto_update_enabled);

    if (badge) {
      if (isRunning) {
        badge.textContent = tx("Oppgraderer...", "Upgrading...");
        badge.className = "rounded-full border border-amber-400/60 bg-amber-500/20 px-2.5 py-0.5 text-[11px] font-extrabold text-amber-200";
      } else if (prog.stage === "failed") {
        badge.textContent = tx("Rullet tilbake", "Rolled back");
        badge.className = "rounded-full border border-rose-400/60 bg-rose-500/20 px-2.5 py-0.5 text-[11px] font-extrabold text-rose-200";
      } else if (hasUpdate) {
        badge.textContent = tx("Ny versjon klar!", "Update available!");
        badge.className = "rounded-full border border-emerald-400/60 bg-emerald-500/20 px-2.5 py-0.5 text-[11px] font-extrabold text-emerald-300";
      } else {
        badge.textContent = tx("Oppdatert", "Up to date");
        badge.className = "rounded-full border border-white/10 bg-white/[0.06] px-2.5 py-0.5 text-[11px] font-bold text-zinc-300";
      }
    }

    if (runBtn) {
      runBtn.disabled = isRunning;
      runBtn.textContent = isRunning
        ? tx("Oppgraderer...", "Upgrading...")
        : hasUpdate
          ? tx("Oppgrader nå", "Upgrade now")
          : tx("Synkroniser / Reparer", "Sync / Repair");
    }
    if (checkBtn) {
      checkBtn.disabled = isRunning;
    }

    if (progBox) {
      const showProg = isRunning || prog.stage === "failed" || (upgradeWasRunning && prog.stage === "completed");
      progBox.classList.toggle("hidden", !showProg);
      if (showProg) {
        const pct = Math.max(0, Math.min(100, Number(prog.percent) || 0));
        if (progMsg) progMsg.textContent = trB(prog.message) || tx("Oppgraderer...", "Upgrading...");
        if (progPct) progPct.textContent = `${pct}%`;
        if (progBar) progBar.value = pct;
        if (logTail) {
          logTail.textContent = upd.log_tail || tx("Venter på logglinjer...", "Waiting for log output...");
          logTail.scrollTop = logTail.scrollHeight;
        }
      }
    }

    if (changelogWrap) {
      clearChildren(changelogWrap);
      const commits = Array.isArray(upd.commits) ? upd.commits : [];
      if (!commits.length) {
        changelogWrap.appendChild(
          el(
            "p",
            "text-xs text-zinc-500",
            trB(upd.check_error) || tx("Trykk «Sjekk nå» for å hente endringslogg fra GitHub.", "Tap 'Check now' to fetch the changelog from GitHub.")
          )
        );
      } else {
        commits.forEach((cm) => {
          const isCurrent = cm.sha && cm.sha === upd.installed_sha;
          const row = el(
            "div",
            isCurrent
              ? "flex flex-wrap items-center justify-between gap-2 rounded-xl border border-emerald-400/35 bg-emerald-500/10 px-3.5 py-2"
              : "flex flex-wrap items-center justify-between gap-2 rounded-xl border border-white/[0.06] bg-zinc-900/80 px-3.5 py-2"
          );
          const left = el("div", "min-w-0 flex-1");
          left.appendChild(el("p", "truncate text-xs font-bold text-zinc-100", cm.message));
          left.appendChild(el("p", "mt-0.5 font-mono text-[10px] text-zinc-400", `${cm.sha} • ${cm.date}`));
          row.appendChild(left);
          if (isCurrent) {
            row.appendChild(
              el(
                "span",
                "rounded-full bg-emerald-500/20 px-2 py-0.5 text-[10px] font-extrabold text-emerald-300",
                tx("Installert", "Installed")
              )
            );
          }
          changelogWrap.appendChild(row);
        });
      }
    }

    if (isRunning) {
      upgradeWasRunning = true;
      startUpgradePolling();
    }
  }

  function startUpgradePolling() {
    if (upgradePollTimer) return;
    upgradePollTimer = setInterval(async () => {
      try {
        const res = await apiRequest("/api/admin/update/status");
        if (res.updater) {
          renderAdminUpdater(res.updater);
          const prog = res.updater.progress || {};
          if (!prog.running) {
            clearInterval(upgradePollTimer);
            upgradePollTimer = null;
            if (prog.stage === "completed") {
              showToast(tx("Oppgradering fullført! Laster inn ny versjon...", "Upgrade complete! Reloading new version..."));
              setTimeout(() => window.location.reload(), 1600);
            } else if (prog.stage === "failed") {
              showToast(trB(prog.message) || tx("Oppgradering feilet – rullet tilbake.", "Upgrade failed – rolled back."), true);
            }
          }
        }
      } catch (_err) {
        // Mens midio-web containeren byttes ut (5–10 sek), vis informativ omstartsmelding uten å avbryte polling!
        const progMsg = document.getElementById("upd-progress-msg");
        const progPct = document.getElementById("upd-progress-pct");
        const progBar = document.getElementById("upd-progress-bar");
        if (progMsg) {
          progMsg.textContent = tx(
            "Starter ny web-tjeneste på nytt – venter på helsesjekk...",
            "Restarting new web service – waiting for health check..."
          );
        }
        if (progPct) progPct.textContent = "90%";
        if (progBar) progBar.value = 90;
      }
    }, 2200);
  }

  function syncCountryUiLabels() {
    const pillLbl = document.getElementById("active-country-pill-label");
    if (pillLbl) {
      pillLbl.textContent = `${activeRadioCountry} • ${getCountryLabel(activeRadioCountry)}`;
    }
    const adminBadge = document.getElementById("admin-active-country-badge");
    if (adminBadge) {
      adminBadge.textContent = `${activeRadioCountry} • ${getCountryLabel(activeRadioCountry)}`;
    }
    document.querySelectorAll(".quick-country-btn").forEach((btn) => {
      const code = (btn.getAttribute("data-quick-country") || "").toUpperCase();
      btn.textContent = `${code} • ${getCountryLabel(code)}`;
      const isAct = code === activeRadioCountry;
      btn.className = isAct
        ? "quick-country-btn rounded-xl border border-amber-400/70 bg-amber-500/20 px-3 py-1.5 text-xs font-extrabold text-amber-200"
        : "quick-country-btn rounded-xl border border-white/10 bg-zinc-900 px-3 py-1.5 text-xs font-bold text-zinc-200 transition hover:border-amber-400/50 hover:text-amber-300";
    });
    const adminSel = document.getElementById("admin-country-select");
    if (adminSel) {
      Array.from(adminSel.options).forEach((opt) => {
        const c = (opt.value || "").toUpperCase();
        if (COUNTRY_LABELS[c]) {
          opt.textContent = `${c} – ${getCountryLabel(c)}${COUNTRY_LABELS[c].curated ? " ★" : ""}`;
        }
      });
    }
    const rbSel = document.getElementById("rb-country-select");
    if (rbSel) {
      Array.from(rbSel.options).forEach((opt) => {
        const c = (opt.value || "").toUpperCase();
        if (c === "ALL") {
          opt.textContent = tx("Alle land (Globalt)", "Worldwide (All countries)");
        } else if (COUNTRY_LABELS[c]) {
          opt.textContent = `${c} – ${getCountryLabel(c)}`;
        }
      });
    }
  }

  function evaluateCountrySuggestionBanner() {
    const banner = document.getElementById("country-suggest-banner");
    const titleEl = document.getElementById("country-suggest-title");
    const subEl = document.getElementById("country-suggest-sub");
    const applyBtn = document.getElementById("country-suggest-apply-btn");
    if (!banner || !titleEl || !subEl || !applyBtn) return;

    const detected = detectBrowserCountry();
    if (!detected || detected === activeRadioCountry || !COUNTRY_LABELS[detected]) {
      banner.classList.add("hidden");
      return;
    }
    try {
      if (window.localStorage.getItem(`midio_dismiss_country_${detected}`) === "1") {
        banner.classList.add("hidden");
        return;
      }
    } catch (_e) {
      // Ignorer
    }

    const detName = getCountryLabel(detected);
    const curName = getCountryLabel(activeRadioCountry);
    titleEl.textContent = tx(
      `Ser ut som du er i ${detName} (${detected}) – boksen viser nå radiokanaler for ${curName}.`,
      `Looks like you're in ${detName} (${detected}) – this Midio box is currently set to ${curName}.`
    );
    subEl.textContent = tx(
      `Vil du bytte standardpakke for radio og Apple Podcasts til ${detName}? Stjernemerkede favoritter og egne kanaler beholdes.`,
      `Switch the radio & Apple Podcasts catalog to ${detName}? Your starred favorites and custom stations are kept.`
    );
    applyBtn.textContent = tx(`Bytt til ${detName}`, `Switch to ${detName}`);
    applyBtn.dataset.targetCountry = detected;
    banner.classList.remove("hidden");
  }

  async function applyRadioCountryPack(targetCode) {
    const code = String(targetCode || "").trim().toUpperCase();
    if (!code) return;

    if (!isAdmin) {
      pendingCountrySwitch = code;
      openModal("login-modal");
      document.getElementById("admin-pin-input")?.focus();
      showToast(
        tx(
          `Skriv inn Admin-PIN for å bytte radioland til ${getCountryLabel(code)}.`,
          `Enter Admin PIN to switch radio country to ${getCountryLabel(code)}.`
        )
      );
      return;
    }

    const applyBtn = document.getElementById("admin-apply-country-btn");
    const suggestBtn = document.getElementById("country-suggest-apply-btn");
    if (applyBtn) applyBtn.disabled = true;
    if (suggestBtn) suggestBtn.disabled = true;

    const cName = getCountryLabel(code);
    showProgressToast(
      tx(
        `Laster radiokanaler og logoer for ${cName} (${code})...`,
        `Loading radio stations and logos for ${cName} (${code})...`
      )
    );

    try {
      await apiRequest("/api/admin/stations/country", "POST", { country_code: code });
      activeRadioCountry = code;
      document.body.dataset.radioCountry = code;
      showToast(tx(`Byttet radiokatalog til ${cName}! Oppdaterer...`, `Switched radio catalog to ${cName}! Reloading...`));
      setTimeout(() => window.location.reload(), 650);
    } catch (err) {
      if (applyBtn) applyBtn.disabled = false;
      if (suggestBtn) suggestBtn.disabled = false;
      showToast(err.message, true);
    }
  }

  function activateAdminTab(tabId) {
    document.querySelectorAll(".admin-tab-btn").forEach((b) => {
      const match = b.getAttribute("data-admin-tab") === tabId;
      b.className = match
        ? "admin-tab-btn inline-flex shrink-0 items-center gap-2.5 rounded-xl bg-white/15 px-3.5 py-2.5 text-left text-xs font-extrabold text-white shadow md:w-full"
        : "admin-tab-btn inline-flex shrink-0 items-center gap-2.5 rounded-xl px-3.5 py-2.5 text-left text-xs font-semibold text-zinc-400 transition hover:bg-white/[0.06] hover:text-white md:w-full";
    });
    document.querySelectorAll(".admin-tab-panel").forEach((panel) => {
      panel.classList.toggle("hidden", panel.id !== tabId);
    });
  }

  function syncTlsProviderFields() {
    const provSel = document.getElementById("tls-provider");
    const tokLabel = document.getElementById("tls-token-label");
    const tokInput = document.getElementById("tls-api-token");
    const secWrap = document.getElementById("tls-secret-wrap");
    const secLabel = document.getElementById("tls-secret-label");
    const secInput = document.getElementById("tls-api-secret");
    const helpEl = document.getElementById("tls-provider-help");
    if (!provSel) return;

    const pid = provSel.value || "domeneshop";
    const meta = latestTlsProviders.find((p) => p.id === pid) || {
      id: pid,
      fields: ["domeneshop", "porkbun"].includes(pid) ? ["api_token", "api_secret"] : ["api_token"],
      token_label_nb: "API-token",
      token_label_en: "API Token",
      secret_label_nb: "API-hemlighet (Secret)",
      secret_label_en: "API Secret",
      help_nb: "",
      help_en: "",
    };

    const isEn = Boolean(window.MidioI18n && window.MidioI18n.isEn());
    if (tokLabel) tokLabel.textContent = (isEn ? meta.token_label_en : meta.token_label_nb) || tx("API-token", "API Token");
    const needsSecret = Array.isArray(meta.fields) && meta.fields.includes("api_secret");
    if (secWrap) secWrap.classList.toggle("hidden", !needsSecret);
    if (secLabel && needsSecret) {
      secLabel.textContent = (isEn ? meta.secret_label_en : meta.secret_label_nb) || tx("API-hemlighet (Secret)", "API Secret");
    }
    if (helpEl) {
      helpEl.textContent = isEn ? meta.help_en || "" : meta.help_nb || "";
    }

    const sameSavedProv = Boolean(latestTlsConfig && latestTlsConfig.provider === pid);
    if (tokInput) {
      tokInput.placeholder =
        sameSavedProv && latestTlsConfig.has_credentials
          ? tx(
              `Lagret (${latestTlsConfig.token_masked}) – la stå tom for å beholde`,
              `Saved (${latestTlsConfig.token_masked}) – leave blank to keep`
            )
          : tx("Lim inn API-token...", "Paste API token...");
    }
    if (secInput) {
      secInput.placeholder =
        sameSavedProv && latestTlsConfig.has_secret
          ? tx("Lagret kryptert – la stå tom for å beholde", "Saved encrypted – leave blank to keep")
          : tx("Lim inn API-secret...", "Paste API secret...");
    }
  }

  function renderAdminTls(tls, overwriteInputs = true) {
    if (!tls) return;
    if (Array.isArray(tls.providers) && tls.providers.length) {
      latestTlsProviders = tls.providers;
    }
    if (tls.config) {
      latestTlsConfig = tls.config;
    }

    const cert = tls.certificate || {};
    const cfg = tls.config || {};
    const prog = tls.progress || {};
    const isRunning = Boolean(prog.running);

    const badge = document.getElementById("tls-status-badge");
    const domsEl = document.getElementById("tls-cert-domains");
    const issEl = document.getElementById("tls-cert-issuer");
    const expEl = document.getElementById("tls-cert-expiry");

    if (domsEl) {
      const sanList = Array.isArray(cert.san_domains) && cert.san_domains.length ? cert.san_domains : [cert.subject_cn || "midio.local"];
      domsEl.textContent = sanList.join(", ");
    }
    if (issEl) {
      issEl.textContent = cert.is_self_signed
        ? tx("Lokalt selvsignert (Self-Signed)", "Local Self-Signed")
        : cert.issuer_cn || "Let's Encrypt";
      issEl.className = cert.is_self_signed
        ? "mt-1 truncate text-xs font-extrabold text-amber-300"
        : "mt-1 truncate text-xs font-extrabold text-emerald-300";
    }
    if (expEl) {
      expEl.textContent = cert.not_after
        ? `${cert.not_after} (${cert.days_remaining} ${tx("dager igjen", "days left")})`
        : "";
    }

    if (badge) {
      if (isRunning) {
        badge.textContent = tx("Bestiller DNS-01...", "Issuing DNS-01...");
        badge.className = "rounded-full border border-amber-400/60 bg-amber-500/20 px-2.5 py-0.5 text-[11px] font-extrabold text-amber-200";
      } else if (cert.is_self_signed) {
        badge.textContent = tx("Selvsignert", "Self-Signed");
        badge.className = "rounded-full border border-white/10 bg-white/[0.06] px-2.5 py-0.5 text-[11px] font-bold text-zinc-300";
      } else if (cert.is_staging) {
        badge.textContent = "Let's Encrypt Staging";
        badge.className = "rounded-full border border-amber-400/60 bg-amber-500/20 px-2.5 py-0.5 text-[11px] font-extrabold text-amber-300";
      } else {
        badge.textContent = tx("Gyldig Let's Encrypt", "Trusted Let's Encrypt");
        badge.className = "rounded-full border border-emerald-400/60 bg-emerald-500/20 px-2.5 py-0.5 text-[11px] font-extrabold text-emerald-300";
      }
    }

    if (overwriteInputs && cfg) {
      const provSel = document.getElementById("tls-provider");
      const domInput = document.getElementById("tls-domains");
      const emailInput = document.getElementById("tls-email");
      const stageCb = document.getElementById("tls-staging-cb");
      const renewCb = document.getElementById("tls-autorenew-cb");
      if (provSel && cfg.provider) provSel.value = cfg.provider;
      if (domInput && cfg.domains !== undefined && !domInput.value) domInput.value = cfg.domains;
      else if (domInput && cfg.domains) domInput.value = cfg.domains;
      if (emailInput && cfg.email !== undefined) emailInput.value = cfg.email;
      if (stageCb) stageCb.checked = Boolean(cfg.staging);
      if (renewCb) renewCb.checked = cfg.auto_renew !== false;
    }
    syncTlsProviderFields();

    const testBtn = document.getElementById("btn-tls-test-dns");
    const issueBtn = document.getElementById("btn-tls-issue");
    if (testBtn) testBtn.disabled = isRunning;
    if (issueBtn) {
      issueBtn.disabled = isRunning;
      issueBtn.textContent = isRunning
        ? tx("Henter sertifikat via DNS-01...", "Issuing certificate via DNS-01...")
        : tx("Hent / Forny sertifikat nå", "Issue / Renew certificate now");
    }

    const progBox = document.getElementById("tls-progress-box");
    const progMsg = document.getElementById("tls-progress-msg");
    const progPct = document.getElementById("tls-progress-pct");
    const progBar = document.getElementById("tls-progress-bar");
    const logTail = document.getElementById("tls-log-tail");
    if (progBox) {
      const showProg = isRunning || prog.stage === "failed" || (tlsWasRunning && prog.stage === "completed");
      progBox.classList.toggle("hidden", !showProg);
      if (showProg) {
        const pct = Math.max(0, Math.min(100, Number(prog.percent) || 0));
        if (progMsg) progMsg.textContent = trB(prog.message) || tx("Arbeider...", "Working...");
        if (progPct) progPct.textContent = `${pct}%`;
        if (progBar) progBar.value = pct;
        if (logTail) {
          const lines = Array.isArray(prog.logs) ? prog.logs.map((ln) => trB(ln)) : [];
          logTail.textContent = lines.join("\n") || "";
          logTail.scrollTop = logTail.scrollHeight;
        }
      }
    }

    if (isRunning) {
      tlsWasRunning = true;
      startTlsIssuancePolling();
    }
  }

  function startTlsIssuancePolling() {
    if (tlsPollTimer) return;
    tlsPollTimer = setInterval(async () => {
      try {
        const res = await apiRequest("/api/admin/tls/status");
        if (res.tls) {
          renderAdminTls(res.tls, false);
          const prog = res.tls.progress || {};
          if (!prog.running) {
            clearInterval(tlsPollTimer);
            tlsPollTimer = null;
            if (prog.stage === "completed") {
              showToast(tx("Nytt HTTPS-sertifikat er aktivt i Nginx!", "New HTTPS certificate is active in Nginx!"));
            } else if (prog.stage === "failed") {
              showToast(trB(prog.message) || tx("Sertifikatbestilling feilet.", "Certificate issuance failed."), true);
            }
          }
        }
      } catch (_e) {
        // Ignorer kort nettverksglipp
      }
    }, 2200);
  }

  function collectTlsFormPayload(testDns = false) {
    return {
      provider: document.getElementById("tls-provider")?.value || "domeneshop",
      domains: (document.getElementById("tls-domains")?.value || "").trim(),
      email: (document.getElementById("tls-email")?.value || "").trim(),
      api_token: (document.getElementById("tls-api-token")?.value || "").trim(),
      api_secret: (document.getElementById("tls-api-secret")?.value || "").trim(),
      staging: Boolean(document.getElementById("tls-staging-cb")?.checked),
      auto_renew: Boolean(document.getElementById("tls-autorenew-cb")?.checked),
      test_dns: Boolean(testDns),
    };
  }

  function renderAdminAccessLock(lockData) {
    if (!lockData) return;
    const mode = String(lockData.mode || "off");
    const hasPin = Boolean(lockData.has_access_pin);
    const badge = document.getElementById("access-lock-badge");
    const modeSel = document.getElementById("access-lock-mode");
    const pinStatus = document.getElementById("access-lock-pin-status");
    const clearBtn = document.getElementById("btn-clear-access-pin");
    const topoText = document.getElementById("access-lock-topo-text");

    if (modeSel) modeSel.value = mode;
    if (badge) {
      const modeLabels = {
        off: tx("Av", "Off"),
        wlan0: tx("Aktiv: Kun wlan0", "Active: wlan0 only"),
        corp: tx("Aktiv: Bedriftsnett", "Active: Corporate LAN"),
        all: tx("Aktiv: Alle nettverk", "Active: All networks"),
      };
      badge.textContent = modeLabels[mode] || mode;
      badge.className =
        mode === "off"
          ? "rounded-full border border-white/10 bg-white/[0.06] px-2.5 py-0.5 text-[10px] font-extrabold text-zinc-300"
          : "rounded-full border border-amber-400/50 bg-amber-500/20 px-2.5 py-0.5 text-[10px] font-extrabold text-amber-200";
    }
    if (pinStatus) {
      pinStatus.textContent = hasPin
        ? tx("Separat Tilgangs-PIN aktiv (+ Admin-PIN)", "Separate Access PIN active (+ Admin PIN)")
        : tx("Kun Admin-PIN", "Admin PIN only");
      pinStatus.className = hasPin
        ? "rounded-full border border-emerald-400/45 bg-emerald-500/15 px-2 py-0.5 text-[10px] font-bold text-emerald-200"
        : "rounded-full border border-white/10 bg-white/[0.05] px-2 py-0.5 text-[10px] font-bold text-zinc-400";
    }
    if (clearBtn) {
      clearBtn.classList.toggle("hidden", !hasPin);
    }
    if (topoText) {
      const topo = lockData.topology || {};
      const parts = [];
      parts.push(
        `${tx("Din tilkobling", "Your connection")}: ${lockData.client_iface || "?"} (${lockData.client_ip || "?"})`
      );
      if (Array.isArray(topo.wlan0_ips) && topo.wlan0_ips.length) {
        parts.push(`wlan0: ${topo.wlan0_ips.join(", ")}`);
      }
      if (Array.isArray(topo.eth_ips) && topo.eth_ips.length) {
        parts.push(`eth0: ${topo.eth_ips.join(", ")}`);
      }
      if (topo.hotspot_active && Array.isArray(topo.hotspot_ips) && topo.hotspot_ips.length) {
        parts.push(`USB-Wi-Fi: ${topo.hotspot_ips.join(", ")}`);
      }
      topoText.textContent = parts.join("  •  ");
    }
  }

  // --- Midio-flåte, Enhetsidentitet (.local), 1-klikks Backup/Kloning & TV-hvileskjermkort ---
  let latestFleetPeers = [];
  let tvWidgetsFormDirty = false;

  function syncTvWidgetsAdminVisibility() {
    const details = document.getElementById("tv-widgets-admin-details");
    const form = document.getElementById("tv-widgets-form");
    const unlockBtn = document.getElementById("tv-widgets-unlock-btn");
    if (details) details.classList.toggle("hidden", !isAdmin);
    if (form) form.classList.toggle("hidden", !isAdmin);
    if (unlockBtn) unlockBtn.classList.toggle("hidden", Boolean(isAdmin));
  }

  function renderTvWidgetsSummary(widgets) {
    syncTvWidgetsAdminVisibility();
    if (!widgets || typeof widgets !== "object") return;
    const wPill = document.getElementById("tv-widget-weather-pill");
    const cPill = document.getElementById("tv-widget-cal-pill");
    const w = widgets.weather;
    const c = widgets.calendar;
    if (wPill) {
      if (w && w.place != null && w.temp_c != null) {
        wPill.textContent = `${w.place} ${Number(w.temp_c).toFixed(0)}°C · ${trB(w.summary || "")}`;
        wPill.classList.remove("hidden");
      } else {
        wPill.classList.add("hidden");
      }
    }
    if (cPill) {
      if (c && c.status_label) {
        cPill.textContent = `${trB(c.status_label)}${c.headline ? " · " + c.headline : ""}`;
        cPill.classList.remove("hidden");
      } else {
        cPill.classList.add("hidden");
      }
    }
    if (widgets.config?.night_dim_mode) {
      syncTvNightDimUiState(String(widgets.config.night_dim_mode));
    }
    const upBox = document.getElementById("tv-upcoming-cal-preview");
    const upList = document.getElementById("tv-upcoming-cal-list");
    if (upBox && upList) {
      const upcoming = Array.isArray(c?.upcoming) ? c.upcoming : [];
      if (upcoming.length > 0) {
        clearChildren(upList);
        upcoming.slice(0, 5).forEach((ev) => {
          const item = el("div", "flex items-center gap-2 rounded-lg border border-white/[0.07] bg-white/[0.03] px-2.5 py-1.5 text-[11px]");
          const dayCls = ev.busy
            ? "shrink-0 rounded bg-amber-500/25 px-1.5 py-0.5 font-mono text-[10px] font-extrabold text-amber-200"
            : (ev.is_today
              ? "shrink-0 rounded bg-emerald-500/25 px-1.5 py-0.5 font-mono text-[10px] font-extrabold text-emerald-200"
              : "shrink-0 rounded bg-sky-500/20 px-1.5 py-0.5 font-mono text-[10px] font-bold text-sky-200");
          item.appendChild(el("span", dayCls, `${ev.day_label || ""} ${ev.time_label || ""}`.trim()));
          item.appendChild(el("span", "truncate font-semibold text-zinc-100", ev.summary || "Avtale"));
          upList.appendChild(item);
        });
        upBox.classList.remove("hidden");
      } else {
        upBox.classList.add("hidden");
      }
    }
    if (isAdmin && !tvWidgetsFormDirty) {
      renderTvWidgetsAdminForm(widgets);
    }
    syncBentoWidgetsFromSummary(widgets);
  }

  function renderTvWidgetsAdminForm(widgets) {
    syncTvWidgetsAdminVisibility();
    if (!widgets || typeof widgets !== "object") return;
    const cfg = widgets.config || {};
    const yrCb = document.getElementById("tv-yr-enabled-cb");
    const yrSel = document.getElementById("tv-yr-city-select");
    const yrSelectedBadge = document.getElementById("tv-yr-selected-badge");
    const yrCoordsBadge = document.getElementById("tv-yr-coords-badge");
    const yrCustomBox = document.getElementById("tv-yr-custom-coords");
    const yrPlace = document.getElementById("tv-yr-place-name");
    const yrLat = document.getElementById("tv-yr-lat");
    const yrLon = document.getElementById("tv-yr-lon");
    const calCb = document.getElementById("tv-cal-enabled-cb");
    const calUrl = document.getElementById("tv-cal-url-input");
    const calErr = document.getElementById("tv-cal-error-text");
    const phCb = document.getElementById("tv-photos-enabled-cb");
    const phInt = document.getElementById("tv-photos-interval");
    const phSummary = document.getElementById("tv-photos-count-summary");
    const phGrid = document.getElementById("tv-photos-grid");

    if (Array.isArray(widgets.locations) && yrSel && yrSel.dataset.loaded !== "1") {
      clearChildren(yrSel);
      widgets.locations.forEach((loc) => {
        const opt = document.createElement("option");
        opt.value = loc.name;
        opt.dataset.locId = loc.id || "";
        opt.dataset.lat = String(loc.lat ?? "");
        opt.dataset.lon = String(loc.lon ?? "");
        opt.textContent = loc.name;
        yrSel.appendChild(opt);
      });
      const custOpt = document.createElement("option");
      custOpt.value = "__custom__";
      custOpt.textContent = tx("Egendefinert sted / søkevalg", "Custom place / search selection");
      yrSel.appendChild(custOpt);
      yrSel.dataset.loaded = "1";
    }

    const activePlaceName = cfg.weather_name || cfg.weather_place || "Namsos";
    const activeLat = cfg.weather_lat != null ? Number(cfg.weather_lat) : 64.4656;
    const activeLon = cfg.weather_lon != null ? Number(cfg.weather_lon) : 11.4978;

    if (yrSelectedBadge) yrSelectedBadge.textContent = activePlaceName;
    if (yrCoordsBadge && Number.isFinite(activeLat) && Number.isFinite(activeLon)) {
      const ns = activeLat >= 0 ? "N" : "S";
      const isEnLang = Boolean(window.MidioI18n && window.MidioI18n.isEn());
      const ew = activeLon >= 0 ? (isEnLang ? "E" : "Ø") : "V";
      yrCoordsBadge.textContent = `${Math.abs(activeLat).toFixed(2)}°${ns}, ${Math.abs(activeLon).toFixed(2)}°${ew}`;
    }

    if (yrCb && cfg.weather_enabled != null) yrCb.checked = Boolean(cfg.weather_enabled);
    if (yrSel) {
      const hasPreset = Array.from(yrSel.options).some((o) => o.value === activePlaceName);
      yrSel.value = hasPreset && cfg.weather_location_id !== "custom" ? activePlaceName : "__custom__";
      if (yrCustomBox) {
        yrCustomBox.classList.toggle("hidden", yrSel.value !== "__custom__");
        yrCustomBox.classList.toggle("grid", yrSel.value === "__custom__");
      }
    }
    if (yrPlace) yrPlace.value = activePlaceName;
    if (yrLat && Number.isFinite(activeLat)) yrLat.value = String(activeLat);
    if (yrLon && Number.isFinite(activeLon)) yrLon.value = String(activeLon);

    if (calCb && cfg.calendar_enabled != null) calCb.checked = Boolean(cfg.calendar_enabled);
    if (calUrl && document.activeElement !== calUrl && cfg.calendar_ical_url != null) {
      calUrl.value = cfg.calendar_ical_url;
    }
    if (calErr) {
      const errTxt = widgets.calendar_error || "";
      calErr.textContent = errTxt;
      calErr.classList.toggle("hidden", !errTxt);
    }

    if (phCb && cfg.photos_enabled != null) phCb.checked = Boolean(cfg.photos_enabled);
    if (phInt && cfg.photos_interval_sec) phInt.value = String(cfg.photos_interval_sec);
    const npVizSel = document.getElementById("tv-np-viz-select");
    if (npVizSel && cfg.now_playing_viz) {
      npVizSel.value = String(cfg.now_playing_viz);
      syncTvVizUiState(String(cfg.now_playing_viz));
    }
    const tvLyrCb = document.getElementById("tv-lyrics-enable-cb");
    if (tvLyrCb && cfg.tv_lyrics_enabled != null) tvLyrCb.checked = Boolean(cfg.tv_lyrics_enabled);
    const cecStbySel = document.getElementById("tv-auto-cec-standby-select");
    if (cecStbySel && cfg.auto_cec_standby_min != null) {
      cecStbySel.value = String(cfg.auto_cec_standby_min);
    }
    if (cfg.night_dim_mode) {
      syncTvNightDimUiState(String(cfg.night_dim_mode));
    }

    const phMeta = widgets.photos || {};
    if (phSummary) {
      const upCnt = Number(phMeta.uploaded_count || 0);
      const usbCnt = Number(phMeta.usb_count || 0);
      const usbPart = usbCnt > 0 ? ` · USB MidioPhotos: ${usbCnt}` : "";
      phSummary.textContent = `${upCnt} / ${phMeta.max_uploaded || 100} ${tx("opplastet", "uploaded")}${usbPart}`;
    }

    if (phGrid && Array.isArray(phMeta.uploaded)) {
      clearChildren(phGrid);
      phMeta.uploaded.forEach((p) => {
        const cell = el("div", "group relative overflow-hidden rounded-lg border border-white/10 bg-black/60");
        const img = document.createElement("img");
        img.src = `/api/admin/tv-widgets/photos/${encodeURIComponent(p.filename)}`;
        img.alt = p.filename;
        img.loading = "lazy";
        img.className = "h-12 w-full object-cover";
        cell.appendChild(img);

        const delBtn = el(
          "button",
          "absolute right-0.5 top-0.5 flex h-5 w-5 items-center justify-center rounded bg-black/80 text-[11px] font-black text-rose-300 opacity-85 transition hover:bg-rose-500 hover:text-zinc-950",
          "×"
        );
        delBtn.type = "button";
        delBtn.title = tx("Slett bilde", "Delete photo");
        delBtn.addEventListener("click", async () => {
          try {
            const res = await apiRequest(`/api/admin/tv-widgets/photos/${encodeURIComponent(p.filename)}`, "DELETE");
            if (res.widgets) renderTvWidgetsAdminForm(res.widgets);
            showToast(tx("Bilde fjernet fra TV-karusellen.", "Photo removed from TV carousel."));
          } catch (err) {
            showToast(err.message, true);
          }
        });
        cell.appendChild(delBtn);
        phGrid.appendChild(cell);
      });
    }
  }

  async function loadAdminTvWidgets(refresh = true) {
    if (!isAdmin) {
      syncTvWidgetsAdminVisibility();
      return;
    }
    try {
      const res = await apiRequest(`/api/admin/tv-widgets?refresh=${refresh ? "1" : "0"}`);
      if (res.widgets) {
        tvWidgetsFormDirty = false;
        renderTvWidgetsSummary(res.widgets);
        renderTvWidgetsAdminForm(res.widgets);
      }
    } catch (_err) {}
  }

  function renderAdminDeviceIdentity(identity) {
    if (!identity || typeof identity !== "object") return;
    const badge = document.getElementById("dev-id-current-badge");
    const dispIn = document.getElementById("dev-id-display-input");
    const hostIn = document.getElementById("dev-id-hostname-input");
    const prevUrl = document.getElementById("dev-id-preview-url");
    if (badge && identity.hostname_local) badge.textContent = identity.hostname_local;
    if (dispIn && document.activeElement !== dispIn && identity.display_name) {
      dispIn.value = identity.display_name;
    }
    if (hostIn && document.activeElement !== hostIn && identity.hostname) {
      hostIn.value = identity.hostname;
    }
    if (prevUrl && identity.hostname_local) {
      prevUrl.textContent = `https://${identity.hostname_local}`;
    }
  }

  function getSelectedBackupCategories() {
    const boxes = Array.from(document.querySelectorAll(".backup-cat-cb"));
    return boxes.filter((cb) => cb.checked).map((cb) => cb.value);
  }

  async function loadFleetOverview(forceRefresh = false) {
    try {
      const data = await apiRequest(`/api/player/fleet${forceRefresh ? "?refresh=1" : ""}`);
      if (data.identity) {
        const hLoc = data.identity.hostname_local || "midio.local";
        const pillLbl = document.getElementById("fleet-host-pill-label");
        const selfHost = document.getElementById("fleet-self-host");
        const selfTitle = document.getElementById("fleet-self-title");
        if (pillLbl) pillLbl.textContent = hLoc;
        if (selfHost) selfHost.textContent = hLoc;
        if (selfTitle && data.identity.display_name) selfTitle.textContent = data.identity.display_name;
      }
      const peers = Array.isArray(data.peers) ? data.peers : [];
      latestFleetPeers = peers;
      renderFleetPopover(peers);

      const cntBadge = document.getElementById("fleet-peer-count-badge");
      if (cntBadge) {
        if (peers.length > 0) {
          cntBadge.textContent = String(peers.length);
          cntBadge.classList.remove("hidden");
        } else {
          cntBadge.classList.add("hidden");
        }
      }

      // Oppdater målvelger for 1-klikks LAN-kloning i Admin
      const cloneSel = document.getElementById("fleet-clone-target-select");
      if (cloneSel) {
        const prev = cloneSel.value;
        const pairedPeers = peers.filter((p) => p.paired && p.peer_id);
        clearChildren(cloneSel);
        if (!pairedPeers.length) {
          const opt = document.createElement("option");
          opt.value = "";
          opt.textContent = tx("— Par en Midio-boks i toppmenyen først —", "— Pair a Midio box in the top menu first —");
          cloneSel.appendChild(opt);
        } else {
          pairedPeers.forEach((p) => {
            const opt = document.createElement("option");
            opt.value = p.peer_id;
            opt.textContent = `${p.display_name} (${p.hostname_local})`;
            cloneSel.appendChild(opt);
          });
          if (prev && pairedPeers.some((p) => p.peer_id === prev)) {
            cloneSel.value = prev;
          }
        }
      }
    } catch (_err) {}
  }

  function renderFleetPopover(peers) {
    const list = document.getElementById("fleet-peers-list");
    if (!list) return;
    clearChildren(list);
    if (!Array.isArray(peers) || !peers.length) {
      list.appendChild(
        el(
          "p",
          "rounded-2xl border border-white/5 bg-white/[0.02] p-3.5 text-center text-xs text-zinc-400",
          tx("Ingen andre Midio-bokser oppdaget på lokalnettet akkurat nå.", "No other Midio devices discovered on your local network right now.")
        )
      );
      return;
    }

    peers.forEach((peer) => {
      const card = el("div", "glass-inset space-y-2.5 rounded-2xl border border-white/10 p-3.5");
      const top = el("div", "flex items-start justify-between gap-2");
      const left = el("div", "min-w-0 flex-1");

      const titleRow = el("div", "flex items-center gap-1.5");
      titleRow.appendChild(
        el("span", peer.online ? "h-2 w-2 shrink-0 rounded-full bg-emerald-400" : "h-2 w-2 shrink-0 rounded-full bg-zinc-500")
      );
      titleRow.appendChild(el("p", "truncate text-sm font-extrabold text-white", peer.display_name || peer.hostname_local));
      if (peer.paired) {
        titleRow.appendChild(
          el("span", "rounded bg-emerald-500/20 px-1.5 py-0.5 text-[9px] font-black uppercase text-emerald-300", tx("Paret", "Paired"))
        );
      }
      left.appendChild(titleRow);
      left.appendChild(el("p", "font-mono text-[11px] text-zinc-400", peer.hostname_local || peer.ip));

      const statusText = peer.playing
        ? `${peer.station_name || peer.track_artist || peer.source}${peer.track_title ? " – " + peer.track_title : ""}`
        : tx("Klar", "Ready");
      left.appendChild(
        el("p", peer.playing ? "mt-1 truncate text-xs font-semibold text-amber-300" : "mt-1 text-xs text-zinc-500", statusText)
      );

      const openLink = document.createElement("a");
      const proto = window.location.protocol === "http:" ? "http:" : "https:";
      openLink.href = `${proto}//${peer.hostname_local || peer.ip}`;
      openLink.target = "_blank";
      openLink.rel = "noopener";
      openLink.className = "shrink-0 rounded-xl border border-white/15 bg-white/[0.06] px-2.5 py-1.5 text-[11px] font-extrabold text-zinc-100 hover:border-amber-400/50 hover:text-amber-200";
      openLink.textContent = tx("Åpne ↗", "Open ↗");

      const rightBtns = el("div", "flex shrink-0 items-center gap-1.5");
      const syncPeerBtn = el(
        "button",
        "rounded-xl border border-emerald-400/40 bg-emerald-500/15 px-2.5 py-1.5 text-[11px] font-extrabold text-emerald-200 hover:bg-emerald-500/25",
        tx("🔗 Synk", "🔗 Group")
      );
      syncPeerBtn.type = "button";
      syncPeerBtn.addEventListener("click", async () => {
        syncPeerBtn.disabled = true;
        try {
          const pName = peer.display_name || peer.hostname || "";
          const res = await apiRequest("/api/player/fleet/group", "POST", { peer_names: [pName], enable: true });
          if (res.status) renderStatus(res.status);
          showToast(tx(`Synkroniserte lyd med ${pName}!`, `Synchronized audio with ${pName}!`));
        } catch (err) {
          showToast(err.message, true);
        } finally {
          syncPeerBtn.disabled = false;
        }
      });
      rightBtns.appendChild(syncPeerBtn);
      rightBtns.appendChild(openLink);

      top.appendChild(left);
      top.appendChild(rightBtns);
      card.appendChild(top);

      if (peer.paired && peer.peer_id) {
        // Handoff + også spill der + stopp
        const actRow = el("div", "flex flex-wrap items-center gap-1.5");
        const moveBtn = el(
          "button",
          "flex-1 rounded-xl bg-amber-500 px-3 py-1.5 text-xs font-extrabold text-zinc-950 shadow hover:bg-amber-400",
          tx("Flytt hit", "Move here")
        );
        moveBtn.type = "button";
        moveBtn.addEventListener("click", async () => {
          moveBtn.disabled = true;
          try {
            const res = await apiRequest("/api/player/fleet/action", "POST", {
              peer_id: peer.peer_id,
              action: "handoff",
              move: true,
            });
            if (res.status) renderStatus(res.status);
            await loadFleetOverview(true);
            showToast(tx(`Flyttet avspilling til ${peer.display_name}!`, `Moved playback to ${peer.display_name}!`));
          } catch (err) {
            showToast(err.message, true);
          } finally {
            moveBtn.disabled = false;
          }
        });
        actRow.appendChild(moveBtn);

        const copyBtn = el(
          "button",
          "rounded-xl border border-amber-400/35 bg-amber-500/15 px-2.5 py-1.5 text-xs font-extrabold text-amber-200 hover:bg-amber-500/25",
          tx("Spill også der", "Play there too")
        );
        copyBtn.type = "button";
        copyBtn.addEventListener("click", async () => {
          copyBtn.disabled = true;
          try {
            await apiRequest("/api/player/fleet/action", "POST", {
              peer_id: peer.peer_id,
              action: "handoff",
              move: false,
            });
            await loadFleetOverview(true);
            showToast(tx(`Spiller nå også på ${peer.display_name}!`, `Now playing on ${peer.display_name} too!`));
          } catch (err) {
            showToast(err.message, true);
          } finally {
            copyBtn.disabled = false;
          }
        });
        actRow.appendChild(copyBtn);

        if (peer.playing) {
          const stopPeerBtn = el(
            "button",
            "rounded-xl border border-rose-400/35 bg-rose-500/15 px-2.5 py-1.5 text-xs font-bold text-rose-200 hover:bg-rose-500/25",
            "■"
          );
          stopPeerBtn.type = "button";
          stopPeerBtn.title = tx("Stopp avspilling på boksen", "Stop playback on device");
          stopPeerBtn.addEventListener("click", async () => {
            try {
              await apiRequest("/api/player/fleet/action", "POST", { peer_id: peer.peer_id, action: "stop" });
              await loadFleetOverview(true);
            } catch (err) {
              showToast(err.message, true);
            }
          });
          actRow.appendChild(stopPeerBtn);
        }
        card.appendChild(actRow);

        // Volumslider for den sammenkoblede boksen
        const volRow = el("div", "flex items-center gap-2 pt-0.5");
        const volLabel = el("span", "w-9 shrink-0 font-mono text-[10px] font-bold text-amber-300", `${peer.volume ?? 55}%`);
        const volRange = document.createElement("input");
        volRange.type = "range";
        volRange.min = "0";
        volRange.max = "100";
        volRange.value = String(peer.volume ?? 55);
        volRange.className = "hifi-range flex-1";
        let peerVolTimer = null;
        volRange.addEventListener("input", () => {
          const v = Number(volRange.value);
          volLabel.textContent = `${v}%`;
          if (peerVolTimer) clearTimeout(peerVolTimer);
          peerVolTimer = setTimeout(() => {
            apiRequest("/api/player/fleet/action", "POST", {
              peer_id: peer.peer_id,
              action: "set_volume",
              volume: v,
            }).catch(() => {});
          }, 160);
        });
        volRow.appendChild(volRange);
        volRow.appendChild(volLabel);
        card.appendChild(volRow);
      } else {
        // Engangs sammenkobling med mål-boksens Admin-PIN
        const pairForm = el("form", "flex items-center gap-1.5 pt-1");
        const pinIn = document.createElement("input");
        pinIn.type = "password";
        pinIn.required = true;
        pinIn.placeholder = tx("Admin-PIN på boksen...", "Target Admin PIN...");
        pinIn.className = "min-w-0 flex-1 rounded-xl border border-white/10 bg-zinc-900 px-2.5 py-1.5 text-xs text-white placeholder-zinc-500 focus:border-amber-400 focus:outline-none";
        const pairBtn = el(
          "button",
          "shrink-0 rounded-xl border border-amber-400/45 bg-amber-500/20 px-3 py-1.5 text-xs font-extrabold text-amber-200 hover:bg-amber-500/30",
          tx("Koble sammen", "Pair box")
        );
        pairBtn.type = "submit";
        pairForm.addEventListener("submit", async (ev) => {
          ev.preventDefault();
          if (!isAdmin) {
            closeAllPopovers();
            openModal("login-modal");
            showToast(tx("Logg inn som Admin først for å pare en ny Midio-boks.", "Log in as Admin first to pair a new Midio box."));
            return;
          }
          pairBtn.disabled = true;
          try {
            await apiRequest("/api/player/fleet/pair", "POST", {
              host: peer.hostname_local || peer.ip,
              admin_pin: pinIn.value.trim(),
            });
            await loadFleetOverview(true);
            showToast(tx(`Koblet sammen med ${peer.display_name}!`, `Paired with ${peer.display_name}!`));
          } catch (err) {
            pairBtn.disabled = false;
            showToast(err.message, true);
          }
        });
        pairForm.appendChild(pinIn);
        pairForm.appendChild(pairBtn);
        card.appendChild(pairForm);
      }

      list.appendChild(card);
    });
  }

  function bindExpansionPackageControls() {
    // 1. Topplinje Midio-flåte popover
    document.getElementById("fleet-switcher-btn")?.addEventListener("click", (ev) => {
      ev.stopPropagation();
      togglePopover("fleet-popover");
    });
    document.getElementById("fleet-refresh-btn")?.addEventListener("click", () => {
      loadFleetOverview(true);
    });
    document.getElementById("fleet-open-rename-btn")?.addEventListener("click", () => {
      closeAllPopovers();
      if (!isAdmin) {
        openModal("login-modal");
        return;
      }
      openModal("admin-modal");
      loadAdminOverview();
      document.querySelector('[data-admin-tab="tab-update"]')?.click();
    });

    // 2. 10-bånds EQ & Auto-Loudness Studio
    document.querySelectorAll("input.eq-vertical-fader").forEach((slider) => {
      const idx = Number(slider.getAttribute("data-eq-band") || "0");
      slider.addEventListener("pointerdown", () => {
        eqDraggingBandIdx = idx;
      });
      const clearDrag = () => {
        if (eqDraggingBandIdx === idx) eqDraggingBandIdx = -1;
      };
      slider.addEventListener("pointerup", clearDrag);
      slider.addEventListener("pointercancel", clearDrag);
      slider.addEventListener("dblclick", () => {
        slider.value = "0";
        slider.dispatchEvent(new Event("input", { bubbles: true }));
      });
      slider.addEventListener("input", () => {
        const val = Number(slider.value) || 0;
        latestEqBands[idx] = val;
        const valSpan = document.querySelector(`span[data-eq-val="${idx}"]`);
        if (valSpan) {
          valSpan.textContent = val > 0.05 ? `+${val.toFixed(val % 1 === 0 ? 0 : 1)}` : val < -0.05 ? val.toFixed(val % 1 === 0 ? 0 : 1) : "0";
        }
        drawEqResponseSvg(latestEqBands, latestEqBands);
        renderDspState("custom");

        if (eqPushDebounceTimer) clearTimeout(eqPushDebounceTimer);
        const outKey = document.getElementById("eq-output-select")?.value || "";
        eqPushDebounceTimer = setTimeout(async () => {
          try {
            const res = await apiRequest("/api/player/eq", "POST", {
              output_key: outKey || undefined,
              bands: latestEqBands.slice(),
            });
            if (res.dsp) renderEqAndDspState(res.dsp);
          } catch (err) {
            showToast(err.message, true);
          }
        }, 115);
      });
    });

    document.getElementById("eq-output-select")?.addEventListener("change", async (ev) => {
      eqUserSelectedOutputKey = ev.target.value || "";
      try {
        const res = await apiRequest(`/api/player/eq?output_key=${encodeURIComponent(eqUserSelectedOutputKey)}`);
        if (res.dsp) renderEqAndDspState(res.dsp);
      } catch (err) {
        showToast(err.message, true);
      }
    });

    document.getElementById("eq-reset-btn")?.addEventListener("click", async () => {
      const outKey = document.getElementById("eq-output-select")?.value || "";
      try {
        const res = await apiRequest("/api/player/eq", "POST", {
          output_key: outKey || undefined,
          reset: true,
        });
        if (res.dsp) renderEqAndDspState(res.dsp);
        showToast(tx("Equalizer nullstilt til 0 dB Flat.", "Equalizer reset to 0 dB Flat."));
      } catch (err) {
        showToast(err.message, true);
      }
    });

    document.getElementById("eq-loudness-cb")?.addEventListener("change", async (ev) => {
      const outKey = document.getElementById("eq-output-select")?.value || "";
      try {
        const res = await apiRequest("/api/player/eq", "POST", {
          output_key: outKey || undefined,
          loudness_enabled: Boolean(ev.target.checked),
        });
        if (res.dsp) renderEqAndDspState(res.dsp);
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // 3. Samlet NRK + Apple Podkastsøk (kildefilter, live-skriving & tøm-knapp)
    document.querySelectorAll(".pod-source-tab").forEach((tab) => {
      tab.addEventListener("click", () => {
        activePodcastSourceFilter = tab.getAttribute("data-pod-source") || "all";
        document.querySelectorAll(".pod-source-tab").forEach((t) => {
          const active = t === tab;
          t.className = active
            ? "pod-source-tab rounded-full bg-white/15 px-3.5 py-1 text-xs font-extrabold text-white shadow"
            : "pod-source-tab rounded-full px-3.5 py-1 text-xs font-bold text-zinc-400 transition hover:text-white";
        });
        const q = document.getElementById("apple-podcast-query")?.value?.trim() || "";
        if (q.length >= 2) searchApplePodcastsCatalog(q);
      });
    });

    const podQueryEl = document.getElementById("apple-podcast-query");
    podQueryEl?.addEventListener("input", () => {
      const val = podQueryEl.value || "";
      document.getElementById("podcast-search-clear-btn")?.classList.toggle("hidden", !val.trim());
      if (podcastSearchDebounceTimer) clearTimeout(podcastSearchDebounceTimer);
      if (val.trim().length < 2) {
        if (!val.trim()) searchApplePodcastsCatalog("");
        return;
      }
      podcastSearchDebounceTimer = setTimeout(() => {
        searchApplePodcastsCatalog(val);
      }, 340);
    });

    document.getElementById("podcast-search-clear-btn")?.addEventListener("click", () => {
      if (podQueryEl) podQueryEl.value = "";
      searchApplePodcastsCatalog("");
    });

    // 4. TV-hvileskjermkort (Yr, Kalender & Foto)
    document.getElementById("tv-widgets-unlock-btn")?.addEventListener("click", () => {
      openModal("login-modal");
    });

    document.getElementById("tv-yr-city-select")?.addEventListener("change", (ev) => {
      tvWidgetsFormDirty = true;
      const selEl = ev.target;
      const isCustom = selEl.value === "__custom__";
      const box = document.getElementById("tv-yr-custom-coords");
      if (box) {
        box.classList.toggle("hidden", !isCustom);
        box.classList.toggle("grid", isCustom);
      }
      if (!isCustom) {
        const chosenOpt = selEl.selectedOptions && selEl.selectedOptions[0];
        const badge = document.getElementById("tv-yr-selected-badge");
        if (badge) badge.textContent = selEl.value;
        if (chosenOpt && chosenOpt.dataset.lat && chosenOpt.dataset.lon) {
          const plEl = document.getElementById("tv-yr-place-name");
          const latEl = document.getElementById("tv-yr-lat");
          const lonEl = document.getElementById("tv-yr-lon");
          if (plEl) plEl.value = selEl.value;
          if (latEl) latEl.value = chosenOpt.dataset.lat;
          if (lonEl) lonEl.value = chosenOpt.dataset.lon;
        }
      }
    });

    let yrSearchTimer = null;
    const yrSearchInput = document.getElementById("tv-yr-search-input");
    const yrSearchBox = document.getElementById("tv-yr-search-results");
    yrSearchInput?.addEventListener("input", () => {
      if (yrSearchTimer) clearTimeout(yrSearchTimer);
      const q = (yrSearchInput.value || "").trim();
      if (q.length < 2) {
        if (yrSearchBox) {
          clearChildren(yrSearchBox);
          yrSearchBox.classList.add("hidden");
        }
        return;
      }
      yrSearchTimer = setTimeout(async () => {
        try {
          const res = await apiRequest(`/api/admin/tv-widgets/weather-search?q=${encodeURIComponent(q)}`);
          if (!yrSearchBox) return;
          clearChildren(yrSearchBox);
          const hits = Array.isArray(res.results) ? res.results : [];
          if (!hits.length) {
            const emptyEl = el("div", "px-3 py-2 text-[11px] text-zinc-400", tx("Ingen steder funnet.", "No places found."));
            yrSearchBox.appendChild(emptyEl);
            yrSearchBox.classList.remove("hidden");
            return;
          }
          hits.forEach((hit) => {
            const btn = el("button", "flex w-full items-center justify-between gap-2 px-3 py-2 text-left transition hover:bg-sky-500/15");
            btn.type = "button";
            const left = el("div", "min-w-0");
            left.appendChild(el("p", "truncate text-xs font-extrabold text-white", hit.name));
            left.appendChild(el("p", "truncate text-[10px] text-zinc-400", hit.subtitle || "Norge"));
            const right = el("span", "shrink-0 font-mono text-[10px] text-sky-300", `${Number(hit.lat).toFixed(2)}, ${Number(hit.lon).toFixed(2)}`);
            btn.appendChild(left);
            btn.appendChild(right);
            btn.addEventListener("click", async () => {
              const yrCbEl = document.getElementById("tv-yr-enabled-cb");
              const selEl = document.getElementById("tv-yr-city-select");
              const plEl = document.getElementById("tv-yr-place-name");
              const latEl = document.getElementById("tv-yr-lat");
              const lonEl = document.getElementById("tv-yr-lon");
              if (yrCbEl) yrCbEl.checked = true;
              if (plEl) plEl.value = hit.name;
              if (latEl) latEl.value = String(hit.lat);
              if (lonEl) lonEl.value = String(hit.lon);
              if (selEl) {
                const matchOpt = Array.from(selEl.options).find((o) => o.value.toLowerCase() === String(hit.name).toLowerCase());
                selEl.value = matchOpt && hit.id !== "custom" ? matchOpt.value : "__custom__";
              }
              yrSearchInput.value = "";
              clearChildren(yrSearchBox);
              yrSearchBox.classList.add("hidden");
              try {
                const saveRes = await apiRequest("/api/admin/tv-widgets", "POST", {
                  config: {
                    weather_enabled: true,
                    weather_location_id: hit.id || "custom",
                    weather_name: hit.name,
                    weather_lat: Number(hit.lat),
                    weather_lon: Number(hit.lon),
                  },
                });
                tvWidgetsFormDirty = false;
                if (saveRes.widgets) {
                  renderTvWidgetsSummary(saveRes.widgets);
                  renderTvWidgetsAdminForm(saveRes.widgets);
                }
                showToast(tx(`Yr-værvarsel satt til ${hit.name}!`, `Yr weather set to ${hit.name}!`));
              } catch (saveErr) {
                showToast(saveErr.message, true);
              }
            });
            yrSearchBox.appendChild(btn);
          });
          yrSearchBox.classList.remove("hidden");
        } catch (_err) {
          // Stille ved midlertidig avbrutt søk
        }
      }, 260);
    });

    document.getElementById("tv-cal-url-input")?.addEventListener("input", (ev) => {
      const v = (ev.target?.value || "").trim();
      const cb = document.getElementById("tv-cal-enabled-cb");
      if (v && cb && !cb.checked) cb.checked = true;
    });

    document.getElementById("tv-widgets-form")?.addEventListener("input", (ev) => {
      if (ev.target && ev.target.id === "tv-yr-search-input") return;
      tvWidgetsFormDirty = true;
    });

    document.getElementById("tv-widgets-form")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const selEl = document.getElementById("tv-yr-city-select");
      const cityVal = selEl?.value || "Namsos";
      let rawCalUrl = (document.getElementById("tv-cal-url-input")?.value || "").trim();
      if (/^webcals?:\/\//i.test(rawCalUrl)) {
        rawCalUrl = "https://" + rawCalUrl.replace(/^webcals?:\/\//i, "");
      }
      const cfg = {
        weather_enabled: Boolean(document.getElementById("tv-yr-enabled-cb")?.checked),
        calendar_enabled: Boolean(document.getElementById("tv-cal-enabled-cb")?.checked),
        calendar_ical_url: rawCalUrl,
        photos_enabled: Boolean(document.getElementById("tv-photos-enabled-cb")?.checked),
        photos_interval_sec: Number(document.getElementById("tv-photos-interval")?.value || "60"),
        now_playing_viz: document.getElementById("tv-np-viz-select")?.value || "cover",
        tv_lyrics_enabled: Boolean(document.getElementById("tv-lyrics-enable-cb")?.checked),
        auto_cec_standby_min: Number(document.getElementById("tv-auto-cec-standby-select")?.value || "20"),
      };
      if (cityVal === "__custom__") {
        cfg.weather_location_id = "custom";
        cfg.weather_name = (document.getElementById("tv-yr-place-name")?.value || "Namsos").trim();
        cfg.weather_lat = Number(document.getElementById("tv-yr-lat")?.value || "64.4656");
        cfg.weather_lon = Number(document.getElementById("tv-yr-lon")?.value || "11.4978");
      } else {
        const chosenOpt = selEl?.selectedOptions && selEl.selectedOptions[0];
        cfg.weather_name = cityVal;
        if (chosenOpt && chosenOpt.dataset.locId) {
          cfg.weather_location_id = chosenOpt.dataset.locId;
        }
      }

      try {
        const res = await apiRequest("/api/admin/tv-widgets", "POST", { config: cfg });
        tvWidgetsFormDirty = false;
        if (res.widgets) {
          renderTvWidgetsSummary(res.widgets);
          renderTvWidgetsAdminForm(res.widgets);
        }
        showToast(tx("TV-hvileskjermkort oppdatert!", "TV standby cards updated!"));
      } catch (err) {
        showToast(err.message, true);
      }
    });

    document.getElementById("tv-photo-upload-input")?.addEventListener("change", async (ev) => {
      const files = Array.from(ev.target.files || []);
      if (!files.length) return;
      let uploadedOk = 0;
      for (const file of files) {
        const fd = new FormData();
        fd.append("file", file);
        try {
          const resp = await fetch("/api/admin/tv-widgets/photos", {
            method: "POST",
            headers: { "X-CSRF-Token": getCsrfToken() },
            body: fd,
          });
          const data = await resp.json();
          if (!resp.ok || !data.ok) throw new Error(data.error || "Upload failed");
          uploadedOk += 1;
          if (data.widgets) renderTvWidgetsAdminForm(data.widgets);
        } catch (err) {
          showToast(err.message, true);
        }
      }
      ev.target.value = "";
      if (uploadedOk > 0) {
        document.getElementById("tv-photos-enabled-cb").checked = true;
        showToast(tx(`Lastet opp ${uploadedOk} bilde(r) til TV-karusellen!`, `Uploaded ${uploadedOk} photo(s) to TV carousel!`));
      }
    });

    // 5. HDMI-CEC TV-fjernkontroll inn & Volum-synk
    document.getElementById("cec-claim-btn")?.addEventListener("click", async () => {
      try {
        const res = await apiRequest("/api/admin/cec", "POST", { action: "claim" });
        renderAdminCecAndKnob(res.cec, null);
        showToast(tx("Midio er nå aktiv HDMI-CEC-kilde – TV-fjernkontrollen er klar!", "Midio is now active HDMI-CEC source – TV remote ready!"));
      } catch (err) {
        showToast(err.message, true);
      }
    });

    document.getElementById("cec-remote-cb")?.addEventListener("change", async (ev) => {
      try {
        const res = await apiRequest("/api/admin/cec", "POST", { remote_enabled: Boolean(ev.target.checked) });
        renderAdminCecAndKnob(res.cec, null);
        showToast(
          ev.target.checked
            ? tx("TV-fjernkontroll via HDMI-CEC aktivert!", "TV remote via HDMI-CEC enabled!")
            : tx("TV-fjernkontroll via HDMI-CEC deaktivert.", "TV remote via HDMI-CEC disabled.")
        );
      } catch (err) {
        showToast(err.message, true);
      }
    });

    document.getElementById("cec-volsync-cb")?.addEventListener("change", async (ev) => {
      try {
        const res = await apiRequest("/api/admin/cec", "POST", { volume_sync: Boolean(ev.target.checked) });
        renderAdminCecAndKnob(res.cec, null);
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // 6. Enhetsidentitet (<navn>.local) i Admin
    const hostInput = document.getElementById("dev-id-hostname-input");
    hostInput?.addEventListener("input", () => {
      const slug = (hostInput.value || "").trim().toLowerCase().replace(/[^a-z0-9-]/g, "");
      const prev = document.getElementById("dev-id-preview-url");
      if (prev) prev.textContent = `https://${slug || "midio"}.local`;
    });

    document.getElementById("device-identity-form")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const disp = (document.getElementById("dev-id-display-input")?.value || "").trim();
      const host = (document.getElementById("dev-id-hostname-input")?.value || "").trim().toLowerCase();
      if (!host) return;
      const saveBtn = document.getElementById("dev-id-save-btn");
      if (saveBtn) saveBtn.disabled = true;
      try {
        const res = await apiRequest("/api/admin/device-identity", "POST", {
          hostname: host,
          display_name: disp,
        });
        if (res.identity) renderAdminDeviceIdentity(res.identity);
        await refreshPlayerStatus(true);
        showToast(
          tx(
            `Enhetsnavn oppdatert til ${res.display_name} (${res.hostname_local})!`,
            `Device renamed to ${res.display_name} (${res.hostname_local})!`
          )
        );
      } catch (err) {
        showToast(err.message, true);
      } finally {
        if (saveBtn) saveBtn.disabled = false;
      }
    });

    // 7. 1-klikks Backup (.json), Fil-import & Flåte-kloning
    document.getElementById("btn-backup-export")?.addEventListener("click", () => {
      const cats = getSelectedBackupCategories();
      if (!cats.length) {
        showToast(tx("Velg minst én kategori å eksportere.", "Select at least one category to export."), true);
        return;
      }
      window.location.href = `/api/admin/backup/export?download=1&categories=${encodeURIComponent(cats.join(","))}`;
    });

    document.getElementById("backup-import-file-input")?.addEventListener("change", async (ev) => {
      const file = ev.target.files && ev.target.files[0];
      if (!file) return;
      const cats = getSelectedBackupCategories();
      const fd = new FormData();
      fd.append("file", file);
      fd.append("categories", cats.join(","));
      try {
        const resp = await fetch("/api/admin/backup/import", {
          method: "POST",
          headers: { "X-CSRF-Token": getCsrfToken() },
          body: fd,
        });
        const data = await resp.json();
        if (!resp.ok || !data.ok) throw new Error(data.error || "Import failed");
        const imp = data.imported || {};
        await loadAdminOverview();
        await refreshPlayerStatus(true);
        showToast(
          tx(
            `Importert! Kanaler: ${imp.stations || 0}, Podkaster: ${imp.podcasts || 0}, Alarmer: ${imp.alarms || 0}`,
            `Imported! Stations: ${imp.stations || 0}, Podcasts: ${imp.podcasts || 0}, Alarms: ${imp.alarms || 0}`
          )
        );
      } catch (err) {
        showToast(err.message, true);
      } finally {
        ev.target.value = "";
      }
    });

    document.getElementById("btn-fleet-clone")?.addEventListener("click", async () => {
      const peerId = document.getElementById("fleet-clone-target-select")?.value || "";
      const cats = getSelectedBackupCategories();
      if (!peerId) {
        showToast(tx("Par en Midio-boks på LAN i toppmenyen først.", "Pair a LAN Midio box in the top menu first."), true);
        return;
      }
      if (!cats.length) {
        showToast(tx("Velg minst én kategori å klone.", "Select at least one category to clone."), true);
        return;
      }
      const btn = document.getElementById("btn-fleet-clone");
      if (btn) btn.disabled = true;
      try {
        const res = await apiRequest("/api/admin/fleet/clone", "POST", {
          peer_id: peerId,
          categories: cats,
        });
        showToast(
          tx(
            `Klonet valgte innstillinger direkte til ${res.target_name} (uten å røre .local-navn eller Admin-PIN)!`,
            `Cloned selected settings directly to ${res.target_name} (.local name and Admin PIN preserved)!`
          )
        );
      } catch (err) {
        showToast(err.message, true);
      } finally {
        if (btn) btn.disabled = false;
      }
    });
  }

  async function loadAdminOverview() {
    try {
      const data = await apiRequest("/api/admin/overview");
      if (data.radio_country) {
        activeRadioCountry = String(data.radio_country).toUpperCase();
        document.body.dataset.radioCountry = activeRadioCountry;
        const adminSel = document.getElementById("admin-country-select");
        if (adminSel) adminSel.value = activeRadioCountry;
        syncCountryUiLabels();
      }
      defaultPinWarning = Boolean(data.default_pin_warning);
      const pinAlert = document.getElementById("default-pin-alert");
      if (pinAlert) pinAlert.classList.toggle("hidden", !defaultPinWarning);

      const simBox = document.getElementById("dev-simulator-box");
      if (simBox) simBox.classList.toggle("hidden", !(isDev || data.is_simulator));

      const hkPin = document.getElementById("homekit-pincode");
      const hkFav = document.getElementById("homekit-favorites-info");
      if (hkPin && data.homekit) hkPin.textContent = data.homekit.pincode || tx("Ikke aktiv", "Inactive");
      if (hkFav && data.homekit && Array.isArray(data.homekit.exposed_favorites)) {
        hkFav.textContent = data.homekit.exposed_favorites.length
          ? `${tx("Eksponerte kanaler i Hjem", "Exposed stations in Home")}: ${data.homekit.exposed_favorites.join(", ")}`
          : tx("Ingen favorittkanaler eksponert ennå.", "No favorite stations exposed yet.");
      }

      renderAdminHardwareReport(data.hardware);
      renderAdminUpdater(data.updater);
      if (data.device_identity) renderAdminDeviceIdentity(data.device_identity);
      if (data.tv_widgets) renderTvWidgetsAdminForm(data.tv_widgets);
      loadFleetOverview(false);
      renderAdminTls(data.tls);
      renderAdminAccessLock(data.access_lock);
      renderAdminAudioOutputs(data.audio_outputs);
      renderAdminBluetooth(data.bluetooth);
      renderAdminCecAndKnob(data.cec, data.hardware_knob);
      renderAdminLineInAndMqtt(data.line_in, data.mqtt, data.room_presets);
      renderAdminEighthGen(data);
      renderAdminAlarms(data.alarms, data.stations, data.room_presets);
      renderAdminPodcasts(data.podcast_feeds);
      renderAdminStations(data.stations);
      loadAdminMovieNas();
    } catch (err) {
      if (err.status === 401) {
        isAdmin = false;
        closeModal("admin-modal");
        openModal("login-modal");
      } else {
        showToast(err.message, true);
      }
    }
  }

  // --- Utvidelsespakke 5–7: Analoge VU / 24-Bånds RTA / 3D Spektrum, TrueRoom, NRK Fra Start, Platespiller, MQTT & Flåte-Synk ---
  let fsVizMode = "cover"; // "cover" | "vu" | "spectrum" | "spectrum3d" | "lyrics"
  let currentTvVizMode = "cover";
  let fsVizTargetVuL = -42;
  let fsVizTargetVuR = -42;
  let fsVizAnimVuL = -42;
  let fsVizAnimVuR = -42;
  let fsVizPeakL = -42;
  let fsVizPeakR = -42;
  const fsVizTargetSpec = new Float32Array(24);
  const fsVizAnimSpec = new Float32Array(24);
  const fsVizPeakSpec = new Float32Array(24);
  let fsVizHistory = Array.from({ length: 18 }, () => new Float32Array(24));
  let fsViz3dPushTick = 0;
  let fsVizPollTimer = null;
  let fsVizRafStarted = false;
  let trueRoomAbort = null;

  const SPEC3D_COLORS = [
    "#38bdf8", "#fb923c", "#f59e0b", "#eab308", "#84cc16", "#34d399",
    "#10b981", "#14b8a6", "#06b6d4", "#0ea5e9", "#3b82f6", "#6366f1",
    "#7c3aed", "#8b5cf6", "#9333ea", "#7e22ce", "#6b21a8", "#4c1d95"
  ];

  function getVizModeShortLabel(mode) {
    if (mode === "vu") return tx("Analog VU", "Analog VU");
    if (mode === "spectrum") return tx("24-Bånds RTA", "24-Band RTA");
    if (mode === "spectrum3d") return tx("3D Spektrum", "3D Spectrum");
    if (mode === "lyrics") return tx("Sangtekst", "Lyrics");
    return tx("Cover", "Cover");
  }

  function syncTvVizUiState(mode) {
    const clean = ["cover", "vu", "spectrum", "spectrum3d", "lyrics"].includes(mode) ? mode : "cover";
    currentTvVizMode = clean;
    const npVizSel = document.getElementById("tv-np-viz-select");
    if (npVizSel && document.activeElement !== npVizSel) npVizSel.value = clean;
    document.querySelectorAll(".tv-quick-viz-pill").forEach((btn) => {
      const act = btn.getAttribute("data-tv-viz-pick") === clean;
      btn.className = act
        ? "tv-quick-viz-pill rounded-lg bg-amber-500 px-2.5 py-1 text-[11px] font-extrabold text-zinc-950 shadow"
        : "tv-quick-viz-pill rounded-lg px-2.5 py-1 text-[11px] font-bold text-zinc-300 transition hover:bg-white/10 hover:text-white";
    });
    const fsTvBtn = document.getElementById("fs-tv-viz-btn");
    if (fsTvBtn) {
      const same = fsVizMode === clean;
      fsTvBtn.textContent = `📺 TV: ${getVizModeShortLabel(clean)}`;
      fsTvBtn.className = same
        ? "rounded-2xl border border-emerald-400/50 bg-emerald-500/20 px-3 py-1.5 text-[11px] font-extrabold text-emerald-200 transition hover:bg-emerald-500/30"
        : "rounded-2xl border border-sky-400/40 bg-sky-500/15 px-3 py-1.5 text-[11px] font-extrabold text-sky-200 transition hover:border-sky-300 hover:bg-sky-500/25";
    }
  }

  function syncTvNightDimUiState(mode) {
    const clean = ["off", "auto", "on"].includes(mode) ? mode : "auto";
    document.querySelectorAll(".tv-night-dim-pill").forEach((btn) => {
      const act = btn.getAttribute("data-tv-night-dim") === clean;
      btn.className = act
        ? "tv-night-dim-pill rounded-lg bg-indigo-500 px-2.5 py-1 text-[11px] font-extrabold text-white shadow"
        : "tv-night-dim-pill rounded-lg px-2.5 py-1 text-[11px] font-bold text-zinc-300 transition hover:bg-white/10 hover:text-white";
    });
  }

  async function applyTvNightDimMode(nextMode) {
    const clean = ["off", "auto", "on"].includes(nextMode) ? nextMode : "auto";
    syncTvNightDimUiState(clean);
    try {
      const res = await apiRequest("/api/player/tv/night-dim", "POST", { mode: clean });
      if (res?.status) renderStatus(res.status);
      if (res?.widgets) renderTvWidgetsSummary(res.widgets);
      const lbl = clean === "on"
        ? tx("TV-skjerm dimmet (Kveldsmodus på)", "TV screen dimmed (Night mode on)")
        : (clean === "off"
          ? tx("TV-kveldsmodus slått av", "TV night mode disabled")
          : tx("TV-kveldsmodus satt til Auto (22:00–06:30)", "TV night mode set to Auto (22:00–06:30)"));
      showToast(lbl);
    } catch (err) {
      showToast(err.message, true);
    }
  }

  async function applyTvVizMode(nextMode) {
    const clean = ["cover", "vu", "spectrum", "spectrum3d", "lyrics"].includes(nextMode) ? nextMode : "cover";
    syncTvVizUiState(clean);
    try {
      const res = await apiRequest("/api/player/tv/viz", "POST", { mode: clean });
      if (res && res.status) renderStatus(res.status);
      showToast(tx(`TV-skjerm viser nå: ${getVizModeShortLabel(clean)}`, `TV screen now showing: ${getVizModeShortLabel(clean)}`));
    } catch (err) {
      showToast(err.message, true);
    }
  }

  function syncFullscreenVizStageVisibility() {
    const cv = document.getElementById("fs-viz-canvas");
    const lyrBox = document.getElementById("fs-lyrics-box");
    const fsImg = document.getElementById("fs-now-img");
    const fsPh = document.getElementById("fs-now-placeholder");
    const showCanvas = fsVizMode === "vu" || fsVizMode === "spectrum" || fsVizMode === "spectrum3d";
    const showLyrics = fsVizMode === "lyrics";
    if (cv) cv.classList.toggle("hidden", !showCanvas);
    if (lyrBox) {
      lyrBox.classList.toggle("hidden", !showLyrics);
      lyrBox.classList.toggle("flex", showLyrics);
    }
    if (showCanvas || showLyrics) {
      fsImg?.classList.add("hidden");
      fsPh?.classList.add("hidden");
    }
    document.querySelectorAll(".fs-viz-pill").forEach((btn) => {
      const act = btn.getAttribute("data-fs-viz") === fsVizMode;
      btn.className = act
        ? "fs-viz-pill rounded-full bg-white/15 px-3 py-1 text-[11px] font-extrabold text-white shadow"
        : "fs-viz-pill rounded-full px-3 py-1 text-[11px] font-bold text-zinc-400 transition hover:text-white";
    });
    syncTvVizUiState(currentTvVizMode);
  }

  function setFullscreenVizMode(nextMode) {
    fsVizMode = ["cover", "vu", "spectrum", "spectrum3d", "lyrics"].includes(nextMode) ? nextMode : "cover";
    syncFullscreenVizStageVisibility();
    if (fsVizMode === "lyrics") {
      fetchAndRenderLiveLyrics(true);
    } else if (fsVizMode === "cover" && lastKnownStatus) {
      renderStatus(lastKnownStatus);
    }
  }

  function fsVuDbToRad(db) {
    const v = Math.max(-42, Math.min(3.2, db));
    let deg;
    if (v <= -20) deg = -46 + ((v + 42) / 22) * 14;
    else if (v <= -3) deg = -32 + ((v + 20) / 17) * 40;
    else if (v <= 0) deg = 8 + ((v + 3) / 3) * 16;
    else deg = 24 + (v / 3.2) * 20;
    return ((deg - 90) * Math.PI) / 180;
  }

  function drawFsAnalogVuDial(ctx, x, y, w, h, label, vuDb, pkDb) {
    const lamp = ctx.createRadialGradient(x + w * 0.5, y + h * 0.38, 16, x + w * 0.5, y + h * 0.55, w * 0.62);
    lamp.addColorStop(0, "#fef3c7");
    lamp.addColorStop(0.62, "#fde68a");
    lamp.addColorStop(1, "#d97706");

    ctx.save();
    ctx.beginPath();
    ctx.roundRect(x, y, w, h, 20);
    ctx.fillStyle = lamp;
    ctx.fill();
    ctx.clip();

    const cx = x + w / 2;
    const cy = y + h + 26;
    const rScale = h * 0.96;

    ctx.beginPath();
    ctx.arc(cx, cy, rScale, fsVuDbToRad(-42), fsVuDbToRad(0));
    ctx.strokeStyle = "#292524";
    ctx.lineWidth = 2.6;
    ctx.stroke();

    ctx.beginPath();
    ctx.arc(cx, cy, rScale, fsVuDbToRad(0), fsVuDbToRad(3.2));
    ctx.strokeStyle = "#dc2626";
    ctx.lineWidth = 5.5;
    ctx.stroke();

    const ticks = [[-20, "-20"], [-10, "-10"], [-7, "-7"], [-5, "-5"], [-3, "-3"], [0, "0"], [3, "+3"]];
    ctx.font = "bold 14px monospace";
    ctx.textAlign = "center";
    ticks.forEach(([dbVal, txt]) => {
      const a = fsVuDbToRad(dbVal);
      const col = dbVal > 0 ? "#dc2626" : "#292524";
      ctx.beginPath();
      ctx.moveTo(cx + (rScale - 15) * Math.cos(a), cy + (rScale - 15) * Math.sin(a));
      ctx.lineTo(cx + (rScale + 2) * Math.cos(a), cy + (rScale + 2) * Math.sin(a));
      ctx.strokeStyle = col;
      ctx.lineWidth = 2.4;
      ctx.stroke();
      ctx.fillStyle = col;
      ctx.fillText(txt, cx + (rScale - 31) * Math.cos(a), cy + (rScale - 31) * Math.sin(a) + 5);
    });

    ctx.fillStyle = "#44403c";
    ctx.font = "900 28px serif";
    ctx.fillText("VU", cx, y + h * 0.56);
    ctx.font = "bold 14px monospace";
    ctx.textAlign = "left";
    ctx.fillText(label, x + 20, y + 28);

    ctx.beginPath();
    ctx.arc(x + w - 28, y + 22, 7, 0, Math.PI * 2);
    ctx.fillStyle = pkDb >= -0.4 ? "#ef4444" : "#451a1a";
    ctx.fill();

    const na = fsVuDbToRad(vuDb);
    const nr = h * 0.92;
    ctx.beginPath();
    ctx.moveTo(cx + 3, cy + 3);
    ctx.lineTo(cx + 3 + nr * Math.cos(na), cy + 3 + nr * Math.sin(na));
    ctx.strokeStyle = "rgba(0,0,0,0.22)";
    ctx.lineWidth = 3.8;
    ctx.stroke();

    ctx.beginPath();
    ctx.moveTo(cx, cy);
    ctx.lineTo(cx + nr * Math.cos(na), cy + nr * Math.sin(na));
    ctx.strokeStyle = "#1c1917";
    ctx.lineWidth = 3.2;
    ctx.lineCap = "round";
    ctx.stroke();

    ctx.beginPath();
    ctx.arc(cx, y + h + 8, 28, 0, Math.PI * 2);
    ctx.fillStyle = "#18181b";
    ctx.fill();
    ctx.restore();
  }

  function drawFsSpectrum3D(ctx, W, H) {
    const nSlices = 18;
    const ox = 40;
    const oy = H - 78;
    const frontW = W - 186;
    const depthDx = 110;
    const depthDy = -204;
    const tiltDy = -18;

    const proj = (b, d, amp) => {
      const t = d / (nSlices - 1);
      const u = b / 23;
      const persp = 1.0 - 0.16 * t;
      const bx = ox + t * depthDx + u * (frontW * persp);
      const by = oy + t * depthDy + u * (tiltDy * persp);
      return [bx, by - amp * 224 * persp];
    };

    const glow = ctx.createRadialGradient(W * 0.52, H * 0.45, 20, W * 0.52, H * 0.48, W * 0.62);
    glow.addColorStop(0, "rgba(56,189,248,0.18)");
    glow.addColorStop(0.55, "rgba(124,58,237,0.10)");
    glow.addColorStop(1, "rgba(6,9,19,0)");
    ctx.fillStyle = "#060913";
    ctx.fillRect(0, 0, W, H);
    ctx.fillStyle = glow;
    ctx.fillRect(0, 0, W, H);

    ctx.fillStyle = "#f8fafc";
    ctx.font = "bold 16px monospace";
    ctx.textAlign = "left";
    ctx.fillText("3D SPECTRUM • WATERFALL", 32, 44);
    ctx.fillStyle = "#38bdf8";
    ctx.textAlign = "right";
    ctx.fillText(`L ${fsVizAnimVuL.toFixed(1)} / R ${fsVizAnimVuR.toFixed(1)} VU`, W - 32, 44);

    // 3D gulv og bakvegg-rutenett
    const [flx, fly] = proj(0, 0, 0);
    const [frx, fry] = proj(23, 0, 0);
    const [blx, bly] = proj(0, nSlices - 1, 0);
    const [brx, bry] = proj(23, nSlices - 1, 0);
    ctx.beginPath();
    ctx.moveTo(flx, fly);
    ctx.lineTo(frx, fry);
    ctx.lineTo(brx, bry);
    ctx.lineTo(blx, bly);
    ctx.closePath();
    ctx.fillStyle = "rgba(15,23,42,0.48)";
    ctx.fill();
    ctx.strokeStyle = "rgba(56,189,248,0.22)";
    ctx.lineWidth = 1.2;
    ctx.stroke();

    [[0.25, "-36"], [0.5, "-24"], [0.75, "-12"], [1.0, "0dB"]].forEach(([frac, lbl]) => {
      const [gx0, gy0] = proj(0, nSlices - 1, frac);
      const [gx1, gy1] = proj(23, nSlices - 1, frac);
      ctx.beginPath();
      ctx.setLineDash([3, 4]);
      ctx.moveTo(gx0, gy0);
      ctx.lineTo(gx1, gy1);
      ctx.strokeStyle = "rgba(148,163,184,0.16)";
      ctx.lineWidth = 1;
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = "#64748b";
      ctx.font = "bold 11px monospace";
      ctx.textAlign = "left";
      ctx.fillText(lbl, gx1 + 7, gy1 + 4);
    });

    const freqAxes = [[0, "32Hz"], [5, "125"], [11, "500"], [16, "2k"], [20, "8k"], [23, "16k"]];
    freqAxes.forEach(([bi]) => {
      const [fx0, fy0] = proj(bi, 0, 0);
      const [fx1, fy1] = proj(bi, nSlices - 1, 0);
      ctx.beginPath();
      ctx.moveTo(fx0, fy0);
      ctx.lineTo(fx1, fy1);
      ctx.strokeStyle = "rgba(56,189,248,0.14)";
      ctx.lineWidth = 1;
      ctx.stroke();
    });

    const frontGrad = ctx.createLinearGradient(flx, 0, frx, 0);
    frontGrad.addColorStop(0, "#22d3ee");
    frontGrad.addColorStop(0.36, "#34d399");
    frontGrad.addColorStop(0.72, "#fbbf24");
    frontGrad.addColorStop(1, "#fb7185");

    for (let d = nSlices - 1; d >= 0; d--) {
      const row = d === 0 ? fsVizAnimSpec : (fsVizHistory[d] || fsVizAnimSpec);
      const [b0x, b0y] = proj(0, d, 0);
      const [b23x, b23y] = proj(23, d, 0);
      const pts = [];
      for (let b = 0; b < 24; b++) pts.push(proj(b, d, Math.max(0.02, row[b] || 0.02)));

      ctx.beginPath();
      ctx.moveTo(b0x, b0y);
      pts.forEach(([px, py]) => ctx.lineTo(px, py));
      ctx.lineTo(b23x, b23y);
      ctx.closePath();
      ctx.fillStyle = d === 0 ? "rgba(7,11,21,0.93)" : "rgba(7,11,21,0.88)";
      ctx.fill();

      if (d === 0) {
        const curt = ctx.createLinearGradient(0, oy - 220, 0, oy);
        curt.addColorStop(0, "rgba(56,189,248,0.36)");
        curt.addColorStop(1, "rgba(14,165,233,0.04)");
        ctx.fillStyle = curt;
        ctx.fill();

        for (let b = 0; b < 24; b++) {
          const [bx, by] = proj(b, 0, 0);
          const [px, py] = pts[b];
          ctx.beginPath();
          ctx.moveTo(bx, by);
          ctx.lineTo(px, py);
          ctx.strokeStyle = "rgba(56,189,248,0.42)";
          ctx.lineWidth = 2;
          ctx.stroke();
        }
      }

      ctx.beginPath();
      pts.forEach(([px, py], idx) => (idx === 0 ? ctx.moveTo(px, py) : ctx.lineTo(px, py)));
      ctx.lineJoin = "round";
      ctx.lineCap = "round";
      if (d > 0) {
        ctx.globalAlpha = Math.max(0.28, 0.94 - (d / nSlices) * 0.62);
        ctx.strokeStyle = SPEC3D_COLORS[Math.min(d, SPEC3D_COLORS.length - 1)];
        ctx.lineWidth = Math.max(1.3, 2.7 - d * 0.08);
        ctx.stroke();
        ctx.globalAlpha = 1;
      } else {
        ctx.globalAlpha = 0.28;
        ctx.strokeStyle = frontGrad;
        ctx.lineWidth = 8.5;
        ctx.stroke();
        ctx.globalAlpha = 1;
        ctx.strokeStyle = frontGrad;
        ctx.lineWidth = 3.5;
        ctx.stroke();
        for (let b = 0; b < 24; b++) {
          if ((row[b] || 0) > 0.12) {
            ctx.beginPath();
            ctx.arc(pts[b][0], pts[b][1], 3.2, 0, Math.PI * 2);
            ctx.fillStyle = "#fef08a";
            ctx.fill();
          }
        }
      }
    }

    ctx.font = "bold 12px monospace";
    ctx.textAlign = "center";
    ctx.fillStyle = "#cbd5e1";
    freqAxes.forEach(([bi, lbl]) => {
      const [lx, ly] = proj(bi, 0, 0);
      ctx.fillText(lbl, lx, ly + 22);
    });
    ctx.textAlign = "left";
    ctx.fillStyle = "#38bdf8";
    ctx.fillText("LIVE", frx + 10, fry + 4);
    ctx.fillStyle = "#8b5cf6";
    ctx.fillText("-1.0s", brx + 8, bry + 18);
  }

  function drawCircularRackVuDial(ctx, cx, cy, r, vuDb, pkDb) {
    ctx.save();

    // Ytre maskinert mørk metallkrage (som i theme-hifi.jpg)
    const bezelGrad = ctx.createLinearGradient(cx - r, cy - r, cx + r, cy + r);
    bezelGrad.addColorStop(0, "#3a404d");
    bezelGrad.addColorStop(0.5, "#151820");
    bezelGrad.addColorStop(1, "#06070a");
    ctx.beginPath();
    ctx.arc(cx, cy, r, 0, Math.PI * 2);
    ctx.fillStyle = bezelGrad;
    ctx.fill();
    ctx.lineWidth = 2;
    ctx.strokeStyle = "#040507";
    ctx.stroke();

    // Indre opplyst krem/rav-skive
    const innerR = r - 11;
    const lamp = ctx.createRadialGradient(cx, cy - innerR * 0.18, innerR * 0.12, cx, cy, innerR);
    lamp.addColorStop(0, "#fffbeb");
    lamp.addColorStop(0.58, "#fde68a");
    lamp.addColorStop(1, "#d97706");

    ctx.beginPath();
    ctx.arc(cx, cy, innerR, 0, Math.PI * 2);
    ctx.fillStyle = lamp;
    ctx.fill();
    ctx.clip();

    // Skala-bue og nåle-anker nede i skiven
    const pivotY = cy + innerR * 0.72;
    const scaleR = innerR * 1.05;

    ctx.beginPath();
    ctx.arc(cx, pivotY, scaleR, fsVuDbToRad(-42), fsVuDbToRad(0));
    ctx.strokeStyle = "#292524";
    ctx.lineWidth = 2.2;
    ctx.stroke();

    ctx.beginPath();
    ctx.arc(cx, pivotY, scaleR, fsVuDbToRad(0), fsVuDbToRad(3.2));
    ctx.strokeStyle = "#dc2626";
    ctx.lineWidth = 4.6;
    ctx.stroke();

    const ticks = [[-20, "20"], [-10, "10"], [-5, "5"], [-3, "3"], [0, "0"], [3, "+3"]];
    ctx.font = "bold 10.5px monospace";
    ctx.textAlign = "center";
    ticks.forEach(([dbVal, txt]) => {
      const a = fsVuDbToRad(dbVal);
      const col = dbVal > 0 ? "#dc2626" : "#292524";
      ctx.beginPath();
      ctx.moveTo(cx + (scaleR - 11) * Math.cos(a), pivotY + (scaleR - 11) * Math.sin(a));
      ctx.lineTo(cx + (scaleR + 1.5) * Math.cos(a), pivotY + (scaleR + 1.5) * Math.sin(a));
      ctx.strokeStyle = col;
      ctx.lineWidth = 1.9;
      ctx.stroke();
      ctx.fillStyle = col;
      ctx.fillText(txt, cx + (scaleR - 22) * Math.cos(a), pivotY + (scaleR - 22) * Math.sin(a) + 3.5);
    });

    ctx.fillStyle = "#292524";
    ctx.font = "900 18px Georgia, serif";
    ctx.fillText("VU", cx, cy + innerR * 0.14);

    // Peak LED
    ctx.beginPath();
    ctx.arc(cx + innerR * 0.52, cy + innerR * 0.12, 4.2, 0, Math.PI * 2);
    ctx.fillStyle = pkDb >= -0.4 ? "#ef4444" : "rgba(69, 26, 26, 0.45)";
    ctx.fill();

    // Ballistisk nål
    const na = fsVuDbToRad(vuDb);
    const nr = scaleR * 0.98;
    ctx.beginPath();
    ctx.moveTo(cx + 2, pivotY + 2);
    ctx.lineTo(cx + 2 + nr * Math.cos(na), pivotY + 2 + nr * Math.sin(na));
    ctx.strokeStyle = "rgba(0,0,0,0.20)";
    ctx.lineWidth = 3;
    ctx.stroke();

    ctx.beginPath();
    ctx.moveTo(cx, pivotY);
    ctx.lineTo(cx + nr * Math.cos(na), pivotY + nr * Math.sin(na));
    ctx.strokeStyle = "#1c1917";
    ctx.lineWidth = 2.4;
    ctx.lineCap = "round";
    ctx.stroke();

    // Mørk metallkappe i bunnen av den runde VU-måleren (som i theme-hifi.jpg)
    ctx.fillStyle = "#14161d";
    ctx.fillRect(cx - innerR, cy + innerR * 0.42, innerR * 2, innerR * 0.65);
    ctx.beginPath();
    ctx.moveTo(cx - innerR, cy + innerR * 0.42);
    ctx.lineTo(cx + innerR, cy + innerR * 0.42);
    ctx.strokeStyle = "#2d3340";
    ctx.lineWidth = 1.5;
    ctx.stroke();

    ctx.restore();
  }

  function drawHifiRackVuMeters() {
    const rackCv = document.getElementById("hifi-rack-vu-canvas");
    if (rackCv) {
      const rctx = rackCv.getContext("2d");
      if (rctx) {
        const rw = rackCv.width;
        const rh = rackCv.height;
        rctx.clearRect(0, 0, rw, rh);
        const radius = Math.min(Math.floor(rh * 0.46), Math.floor(rw * 0.23));
        drawCircularRackVuDial(rctx, Math.floor(rw * 0.26), Math.floor(rh * 0.5), radius, fsVizAnimVuL, fsVizPeakL);
        drawCircularRackVuDial(rctx, Math.floor(rw * 0.74), Math.floor(rh * 0.5), radius, fsVizAnimVuR, fsVizPeakR);
      }
    }

    const extraCv = document.getElementById("extra-vu-canvas");
    if (extraCv && !extraCv.closest(".home-module-card")?.classList.contains("hidden")) {
      const ectx = extraCv.getContext("2d");
      if (ectx) {
        const ew = extraCv.width;
        const eh = extraCv.height;
        ectx.clearRect(0, 0, ew, eh);
        const radius = Math.min(Math.floor(eh * 0.45), Math.floor(ew * 0.22));
        drawCircularRackVuDial(ectx, Math.floor(ew * 0.27), Math.floor(eh * 0.5), radius, fsVizAnimVuL, fsVizPeakL);
        drawCircularRackVuDial(ectx, Math.floor(ew * 0.73), Math.floor(eh * 0.5), radius, fsVizAnimVuR, fsVizPeakR);
      }
    }
  }

  function isHomeVuModuleVisible() {
    const listenView = document.getElementById("view-listen");
    if (!listenView || listenView.classList.contains("hidden")) return false;
    if (document.documentElement.dataset.theme === "hifi") return true;
    const vuMod = document.querySelector('[data-home-module="vu_meter"]');
    return Boolean(vuMod && !vuMod.classList.contains("hidden"));
  }

  function renderFsVizFrame() {
    const modal = document.getElementById("fullscreen-player-modal");
    const cv = document.getElementById("fs-viz-canvas");
    const fsActive = Boolean(
      modal && !modal.classList.contains("hidden") && cv && (fsVizMode === "vu" || fsVizMode === "spectrum" || fsVizMode === "spectrum3d")
    );
    const hifiRackActive = isHomeVuModuleVisible();

    if (fsActive || hifiRackActive) {
      fsVizAnimVuL += (fsVizTargetVuL - fsVizAnimVuL) * 0.28;
      fsVizAnimVuR += (fsVizTargetVuR - fsVizAnimVuR) * 0.28;
    }

    if (hifiRackActive) {
      drawHifiRackVuMeters();
    }

    if (fsActive) {
      const ctx = cv.getContext("2d");
      const W = cv.width;
      const H = cv.height;
      ctx.clearRect(0, 0, W, H);
      ctx.fillStyle = "#090b12";
      ctx.fillRect(0, 0, W, H);

      for (let i = 0; i < 24; i++) {
        fsVizAnimSpec[i] += (fsVizTargetSpec[i] - fsVizAnimSpec[i]) * 0.34;
        fsVizPeakSpec[i] = Math.max(fsVizAnimSpec[i], fsVizPeakSpec[i] - 0.011);
      }
      fsViz3dPushTick = (fsViz3dPushTick + 1) % 3;
      if (fsViz3dPushTick === 0) {
        fsVizHistory.pop();
        fsVizHistory.unshift(Float32Array.from(fsVizAnimSpec));
      }

      if (fsVizMode === "vu") {
        drawFsAnalogVuDial(ctx, 26, 26, W - 52, 274, "LEFT CHANNEL", fsVizAnimVuL, fsVizPeakL);
        drawFsAnalogVuDial(ctx, 26, 322, W - 52, 274, "RIGHT CHANNEL", fsVizAnimVuR, fsVizPeakR);
        ctx.fillStyle = "#71717a";
        ctx.font = "bold 13px monospace";
        ctx.textAlign = "center";
        ctx.fillText("MIDIO STEREO REFERENCE", W / 2, H - 14);
      } else if (fsVizMode === "spectrum3d") {
        drawFsSpectrum3D(ctx, W, H);
      } else {
        const gx = 32;
        const gy = 72;
        const gw = W - 64;
        const gh = H - 134;

        ctx.fillStyle = "#e4e4e7";
        ctx.font = "bold 15px monospace";
        ctx.textAlign = "left";
        ctx.fillText("24-BAND REALTIME RTA", gx, 44);
        ctx.fillStyle = "#fbbf24";
        ctx.textAlign = "right";
        ctx.fillText(`L ${fsVizAnimVuL.toFixed(1)} / R ${fsVizAnimVuR.toFixed(1)} VU`, W - 32, 44);

        ctx.strokeStyle = "rgba(255,255,255,0.07)";
        ctx.lineWidth = 1;
        for (let g = 1; g < 5; g++) {
          const ly = gy + (gh * g) / 5;
          ctx.beginPath();
          ctx.moveTo(gx, ly);
          ctx.lineTo(gx + gw, ly);
          ctx.stroke();
        }

        const barGrad = ctx.createLinearGradient(0, gy + gh, 0, gy);
        barGrad.addColorStop(0, "#10b981");
        barGrad.addColorStop(0.66, "#f59e0b");
        barGrad.addColorStop(1, "#fb7185");

        const step = gw / 24;
        const bw = Math.max(8, step - 5);
        for (let i = 0; i < 24; i++) {
          const bh = Math.max(6, fsVizAnimSpec[i] * gh);
          const bx = gx + i * step + 2;
          const by = gy + gh - bh;
          ctx.fillStyle = barGrad;
          ctx.beginPath();
          ctx.roundRect(bx, by, bw, bh, 4);
          ctx.fill();

          const capY = Math.max(gy, gy + gh - fsVizPeakSpec[i] * gh - 6);
          ctx.fillStyle = "#fef08a";
          ctx.fillRect(bx, capY, bw, 3.5);
        }

        ctx.fillStyle = "#71717a";
        ctx.font = "bold 13px monospace";
        ctx.textAlign = "center";
        [[0, "32"], [5, "125"], [11, "500"], [16, "2k"], [20, "8k"], [23, "16k"]].forEach(([idx, lbl]) => {
          ctx.fillText(lbl, gx + idx * step + bw / 2, gy + gh + 26);
        });
      }
    }
    requestAnimationFrame(renderFsVizFrame);
  }

  function renderAdminLineInAndMqtt(lineIn, mqtt, roomPresets) {
    const liBadge = document.getElementById("linein-status-badge");
    const liCb = document.getElementById("linein-autosense-cb");
    const liThresh = document.getElementById("linein-threshold-input");
    const liSil = document.getElementById("linein-silence-input");
    const liScene = document.getElementById("linein-scene-select");
    const liInfo = document.getElementById("linein-device-info");

    if (liScene && Array.isArray(roomPresets)) {
      clearChildren(liScene);
      const defOpt = el("option", "", tx("Nåværende høyttalere", "Current speakers"));
      defOpt.value = "0";
      liScene.appendChild(defOpt);
      roomPresets.forEach((rp) => {
        const opt = el("option", "", rp.name);
        opt.value = String(rp.id);
        liScene.appendChild(opt);
      });
    }

    if (lineIn && typeof lineIn === "object") {
      const lcfg = lineIn.config || {};
      if (liCb && lcfg.auto_sense_enabled != null) liCb.checked = Boolean(lcfg.auto_sense_enabled);
      if (liThresh && lcfg.threshold_dbfs != null) liThresh.value = String(lcfg.threshold_dbfs);
      if (liSil && lcfg.silence_stop_sec != null) liSil.value = String(lcfg.silence_stop_sec);
      if (liScene && lcfg.auto_preset_id != null) liScene.value = String(lcfg.auto_preset_id);
      if (liBadge) {
        if (lineIn.available && lineIn.active_device) {
          liBadge.textContent = `${lineIn.level_dbfs ?? -76} dBFS`;
          liBadge.className = "rounded-full border border-emerald-400/45 bg-emerald-500/15 px-2.5 py-0.5 font-mono text-[11px] font-extrabold text-emerald-300";
        } else {
          liBadge.textContent = tx("Ingen USB-inngang", "No USB input");
          liBadge.className = "rounded-full border border-white/10 bg-white/[0.05] px-2.5 py-0.5 text-[11px] font-bold text-zinc-400";
        }
      }
      if (liInfo) {
        liInfo.textContent = lineIn.active_device
          ? `${tx("Aktiv inngang", "Active input")}: ${lineIn.active_device.name}`
          : tx("Plugg inn USB-platespiller eller USB-lydkort for automatisk deteksjon.", "Plug in a USB turntable or USB audio interface for auto-detection.");
      }
    }

    const mqBadge = document.getElementById("mqtt-status-badge");
    const mqCb = document.getElementById("mqtt-enable-cb");
    const mqHost = document.getElementById("mqtt-host-input");
    const mqPort = document.getElementById("mqtt-port-input");
    const mqUser = document.getElementById("mqtt-user-input");
    const mqPass = document.getElementById("mqtt-pass-input");
    const mqTopic = document.getElementById("mqtt-topic-info");
    const mqRepubBtn = document.getElementById("mqtt-republish-btn");
    const mqWizard = document.getElementById("mqtt-wizard-details");

    if (mqtt && typeof mqtt === "object") {
      const mcfg = mqtt.config || {};
      const entCount = Number(mqtt.entity_count || 15);
      if (mqCb && document.activeElement !== mqCb && mcfg.enabled != null) mqCb.checked = Boolean(mcfg.enabled);
      if (mqHost && document.activeElement !== mqHost && mcfg.broker_host != null) mqHost.value = mcfg.broker_host;
      if (mqPort && document.activeElement !== mqPort && mcfg.broker_port != null) mqPort.value = String(mcfg.broker_port);
      if (mqUser && document.activeElement !== mqUser && mcfg.username != null) mqUser.value = mcfg.username;
      if (mqPass && document.activeElement !== mqPass) mqPass.value = mcfg.has_password ? "********" : "";
      if (mqRepubBtn) {
        mqRepubBtn.classList.toggle("hidden", !mqtt.connected);
      }
      if (mqWizard && !mqWizard.dataset.userToggled) {
        if (!mcfg.broker_host || (mqtt.enabled && !mqtt.connected && mqtt.last_error_code === "connection_refused")) {
          mqWizard.open = true;
        }
      }
      if (mqBadge) {
        if (mqtt.connected) {
          mqBadge.textContent = tx(
            `Tilkoblet • ${entCount} entiteter`,
            `Connected • ${entCount} entities`
          );
          mqBadge.className = "rounded-full border border-emerald-400/50 bg-emerald-500/20 px-2.5 py-1 text-[11px] font-extrabold text-emerald-200";
        } else if (mqtt.enabled) {
          if (mqtt.last_error_code === "auth_failed") {
            mqBadge.textContent = tx("Feil brukernavn/passord", "Auth failed");
            mqBadge.className = "rounded-full border border-rose-400/50 bg-rose-500/20 px-2.5 py-1 text-[11px] font-extrabold text-rose-200";
          } else if (mqtt.last_error_code === "connection_refused") {
            mqBadge.textContent = tx("Port stengt (sjekk Mosquitto)", "Port closed (check Mosquitto)");
            mqBadge.className = "rounded-full border border-amber-400/50 bg-amber-500/20 px-2.5 py-1 text-[11px] font-extrabold text-amber-200";
          } else {
            mqBadge.textContent = mqtt.last_error ? tx("Feil ved tilkobling", "Connection error") : tx("Kobler til...", "Connecting...");
            mqBadge.className = "rounded-full border border-amber-400/45 bg-amber-500/15 px-2.5 py-1 text-[11px] font-extrabold text-amber-300";
          }
        } else {
          mqBadge.textContent = tx("Av", "Off");
          mqBadge.className = "rounded-full border border-white/10 bg-white/[0.05] px-2.5 py-1 text-[11px] font-bold text-zinc-400";
        }
      }
      if (mqTopic) {
        if (mqtt.last_error) {
          mqTopic.textContent = mqtt.last_error;
          mqTopic.className = "font-mono text-[11px] text-amber-300";
        } else {
          const txRx = mqtt.connected ? ` • TX ${Number(mqtt.messages_tx || 0)} / RX ${Number(mqtt.messages_rx || 0)}` : "";
          mqTopic.textContent = mqtt.base_topic ? `Topic: ${mqtt.base_topic}/#${txRx}` : "";
          mqTopic.className = "truncate font-mono text-[11px] text-zinc-300";
        }
      }
    }
  }

  async function refreshNrkLiveCards() {
    try {
      const res = await apiRequest("/api/player/nrk/guide");
      if (!res || !res.ok || !res.programs) return;
      const progs = res.programs;
      document.querySelectorAll("[data-nrk-channel]").forEach((card) => {
        if (!card.hasAttribute("data-station-card")) return;
        const ch = (card.getAttribute("data-nrk-channel") || "").trim().toLowerCase();
        if (!ch) return;
        const info = progs[ch] || (ch.startsWith("p1_") ? progs.p1 : null);
        if (!info || !info.program_title) return;
        const progEl = card.querySelector(".nrk-card-program");
        const barSvg = card.querySelector(".nrk-card-progress");
        const barFill = card.querySelector(".nrk-card-progress-fill");
        const rstBtn = card.querySelector(".nrk-card-restart-btn");
        if (progEl) {
          const spanPart = info.time_span ? ` · ${info.time_span}` : "";
          progEl.textContent = `${info.program_title}${spanPart}`;
          progEl.classList.remove("hidden");
        }
        if (barSvg && barFill && info.progress_pct > 0) {
          barFill.setAttribute("width", String(info.progress_pct));
          barSvg.classList.remove("hidden");
        }
        if (rstBtn) {
          rstBtn.classList.toggle("hidden", !info.can_restart);
          rstBtn.classList.toggle("flex", Boolean(info.can_restart));
        }
      });
    } catch (_e) {}
  }

  async function triggerNrkRestart(stationId) {
    try {
      showProgressToast(tx("Henter NRK-program fra første sekund...", "Fetching NRK program from the beginning..."));
      const res = await apiRequest("/api/player/nrk/restart", "POST", stationId ? { station_id: Number(stationId) } : {});
      if (res.status) renderStatus(res.status);
      const title = res.restarted?.title || tx("Programmet", "Program");
      showToast(tx(`Spiller «${title}» fra begynnelsen!`, `Playing "${title}" from the beginning!`));
    } catch (err) {
      showToast(err.message, true);
    }
  }

  function bindSeventhGenerationControls() {
    // 1. Fullskjerm Cover / Analog VU / 24-Bånds RTA / 3D Spektrum + direkte 1-klikks TV-velger
    document.querySelectorAll(".fs-viz-pill").forEach((btn) => {
      btn.addEventListener("click", () => {
        setFullscreenVizMode(btn.getAttribute("data-fs-viz") || "cover");
      });
    });
    document.querySelectorAll(".tv-quick-viz-pill").forEach((btn) => {
      btn.addEventListener("click", () => {
        applyTvVizMode(btn.getAttribute("data-tv-viz-pick") || "cover");
      });
    });
    document.getElementById("fs-tv-viz-btn")?.addEventListener("click", () => {
      const order = ["cover", "vu", "spectrum", "spectrum3d", "lyrics"];
      const next = fsVizMode !== currentTvVizMode
        ? fsVizMode
        : order[(order.indexOf(currentTvVizMode) + 1) % order.length];
      applyTvVizMode(next);
    });
    document.getElementById("fs-artwork-frame")?.addEventListener("click", (ev) => {
      if (ev.target.closest("#fs-lyr-minus-btn, #fs-lyr-plus-btn")) return;
      const order = ["cover", "vu", "spectrum", "spectrum3d", "lyrics"];
      const next = order[(order.indexOf(fsVizMode) + 1) % order.length];
      setFullscreenVizMode(next);
    });

    if (!fsVizRafStarted) {
      fsVizRafStarted = true;
      requestAnimationFrame(renderFsVizFrame);
      fsVizPollTimer = setInterval(async () => {
        const modal = document.getElementById("fullscreen-player-modal");
        const fsActive = Boolean(modal && !modal.classList.contains("hidden") && fsVizMode !== "cover");
        const hifiRackActive = isHomeVuModuleVisible();
        if (!fsActive && !hifiRackActive) return;
        if (!lastKnownStatus || !lastKnownStatus.playing) {
          fsVizTargetVuL = -42;
          fsVizTargetVuR = -42;
          fsVizPeakL = -42;
          fsVizPeakR = -42;
          fsVizTargetSpec.fill(0.02);
          return;
        }
        try {
          const vz = await apiRequest("/api/player/viz");
          if (vz && vz.ok && vz.viz) {
            fsVizTargetVuL = Number(vz.viz.vu_l_db ?? -42);
            fsVizTargetVuR = Number(vz.viz.vu_r_db ?? -42);
            fsVizPeakL = Number(vz.viz.peak_l_db ?? -42);
            fsVizPeakR = Number(vz.viz.peak_r_db ?? -42);
            const sp = Array.isArray(vz.viz.spectrum) ? vz.viz.spectrum : [];
            for (let i = 0; i < 24; i++) fsVizTargetSpec[i] = Number(sp[i] ?? 0.02);
          }
        } catch (_e) {}
      }, 210);
    }

    // 2. NRK Sanntids-programkort + «⟲ Start programmet fra begynnelsen»
    setTimeout(refreshNrkLiveCards, 700);
    setInterval(refreshNrkLiveCards, 35000);

    document.addEventListener("click", (ev) => {
      const rstBtn = ev.target.closest("[data-action='nrk-restart-station']");
      if (rstBtn) {
        ev.preventDefault();
        ev.stopPropagation();
        triggerNrkRestart(rstBtn.getAttribute("data-station-id"));
      }
    });
    document.getElementById("fs-nrk-restart-btn")?.addEventListener("click", () => {
      const sid = lastKnownStatus?.station?.id || null;
      triggerNrkRestart(sid);
    });

    // 3. Midio TrueRoom – 12s Akustisk Romkorreksjon i nettleseren
    const trStartBtn = document.getElementById("trueroom-start-btn");
    const trCancelBtn = document.getElementById("trueroom-cancel-btn");
    const trWrap = document.getElementById("trueroom-progress-wrap");
    const trBar = document.getElementById("trueroom-progress-bar");
    const trTxt = document.getElementById("trueroom-status-text");

    trStartBtn?.addEventListener("click", async () => {
      if (!window.MidioTrueRoom) {
        showToast(tx("TrueRoom DSP-modul er ikke lastet.", "TrueRoom DSP module not loaded."), true);
        return;
      }
      const outKey = document.getElementById("eq-output-select")?.value || "";
      trStartBtn.classList.add("hidden");
      trCancelBtn?.classList.remove("hidden");
      trWrap?.classList.remove("hidden");
      if (trBar) trBar.value = 0;
      if (trTxt) trTxt.textContent = tx("Starter 12s romsveip – hold mobilen stille i lytteposisjon...", "Starting 12s room sweep – hold phone steady at listening spot...");

      trueRoomAbort = new AbortController();
      try {
        const startRes = await apiRequest("/api/player/eq/trueroom/start", "POST", { output_key: outKey });
        const spec = startRes.sweep_spec || { total_sec: 12.0 };
        const analysis = await window.MidioTrueRoom.recordAndAnalyzeRoom(
          Number(spec.total_sec || 12.0),
          spec,
          ({ pct, dbfs }) => {
            if (trBar) trBar.value = pct;
            if (trTxt) trTxt.textContent = `${tx("Måler romakustikk", "Measuring room acoustics")}: ${pct}% (${dbfs} dBFS)`;
          },
          trueRoomAbort.signal
        );

        if (!analysis || !analysis.ok) {
          await apiRequest("/api/player/eq/trueroom/finish", "POST", { apply: false, output_key: outKey });
          const msg = analysis?.reason === "low_snr"
            ? tx("For svakt lydsignal i mikrofonen. Skru opp volumet litt og prøv igjen.", "Signal too quiet at microphone. Turn volume up slightly and retry.")
            : tx("Rommålingen ble for kort. Prøv igjen.", "Room measurement too short. Please retry.");
          if (trTxt) trTxt.textContent = msg;
          showToast(msg, true);
        } else {
          const finRes = await apiRequest("/api/player/eq/trueroom/finish", "POST", {
            apply: true,
            output_key: outKey,
            correction_bands: analysis.correctionDb,
          });
          if (finRes.dsp) renderEqAndDspState(finRes.dsp);
          if (finRes.status) renderStatus(finRes.status);
          if (trBar) trBar.value = 100;
          if (trTxt) {
            trTxt.textContent = tx(
              `TrueRoom lagret! SNR ${analysis.snrDb} dB · Kurve: [${analysis.correctionDb.map((v) => (v > 0 ? `+${v}` : v)).join(", ")}] dB`,
              `TrueRoom applied! SNR ${analysis.snrDb} dB · Curve: [${analysis.correctionDb.map((v) => (v > 0 ? `+${v}` : v)).join(", ")}] dB`
            );
          }
          showToast(tx("Midio TrueRoom 10-bånds romkorreksjon aktivert!", "Midio TrueRoom 10-band room correction applied!"));
        }
      } catch (err) {
        await apiRequest("/api/player/eq/trueroom/finish", "POST", { apply: false, output_key: outKey }).catch(() => {});
        if (err && err.message !== "aborted") {
          if (trTxt) trTxt.textContent = err.message;
          showToast(err.message, true);
        }
      } finally {
        trueRoomAbort = null;
        trStartBtn.classList.remove("hidden");
        trCancelBtn?.classList.add("hidden");
      }
    });

    trCancelBtn?.addEventListener("click", async () => {
      if (trueRoomAbort) trueRoomAbort.abort();
      const outKey = document.getElementById("eq-output-select")?.value || "";
      await apiRequest("/api/player/eq/trueroom/finish", "POST", { apply: false, output_key: outKey }).catch(() => {});
      if (trTxt) trTxt.textContent = tx("Kalibrering avbrutt.", "Calibration cancelled.");
    });

    // 4. Platespiller / USB Line-In
    const startLineInNow = async () => {
      try {
        const res = await apiRequest("/api/player/linein/start", "POST", {});
        if (res.status) renderStatus(res.status);
        showToast(tx("Platespiller / USB Line-In aktivert!", "Turntable / USB Line-In activated!"));
      } catch (err) {
        showToast(err.message, true);
      }
    };
    document.getElementById("radio-linein-pill-btn")?.addEventListener("click", startLineInNow);
    document.getElementById("linein-play-now-btn")?.addEventListener("click", startLineInNow);

    document.getElementById("linein-config-form")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const cfg = {
        auto_sense_enabled: Boolean(document.getElementById("linein-autosense-cb")?.checked),
        threshold_dbfs: Number(document.getElementById("linein-threshold-input")?.value || "-42"),
        silence_stop_sec: Number(document.getElementById("linein-silence-input")?.value || "45"),
        auto_preset_id: Number(document.getElementById("linein-scene-select")?.value || "0"),
      };
      try {
        const res = await apiRequest("/api/admin/linein", "POST", { config: cfg });
        renderAdminLineInAndMqtt(res.line_in, null, null);
        showToast(tx("Platespiller / Line-In-innstillinger lagret!", "Turntable / Line-In settings saved!"));
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // 5. MQTT & Home Assistant Auto-Discovery (med LAN-søk, tilkoblingstest og oppsettsveiviser)
    const mqWizardEl = document.getElementById("mqtt-wizard-details");
    mqWizardEl?.addEventListener("toggle", () => {
      mqWizardEl.dataset.userToggled = "1";
    });

    function isSafeLocalHttpUrl(rawUrl) {
      return typeof rawUrl === "string" && /^https?:\/\/(?:\d{1,3}\.){3}\d{1,3}(?::\d{1,5})?\/?$/.test(rawUrl.trim());
    }

    function renderMqttFeedbackBox(tone, titleText, detailText, haUrl) {
      const box = document.getElementById("mqtt-test-feedback");
      if (!box) return;
      box.replaceChildren();
      box.classList.remove("hidden");
      if (tone === "ok") {
        box.className = "mt-3 rounded-xl border border-emerald-400/45 bg-emerald-500/15 p-3 text-xs text-emerald-100";
      } else if (tone === "warn") {
        box.className = "mt-3 rounded-xl border border-amber-400/45 bg-amber-500/15 p-3 text-xs text-amber-100";
      } else {
        box.className = "mt-3 rounded-xl border border-rose-400/45 bg-rose-500/15 p-3 text-xs text-rose-100";
      }
      const hdr = document.createElement("div");
      hdr.className = "flex flex-wrap items-center justify-between gap-2";
      const strong = document.createElement("p");
      strong.className = "font-extrabold";
      strong.textContent = titleText;
      hdr.appendChild(strong);
      if (isSafeLocalHttpUrl(haUrl)) {
        const link = document.createElement("a");
        link.href = haUrl.trim();
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.className = "rounded-lg border border-white/20 bg-zinc-950/60 px-2.5 py-1 text-[11px] font-extrabold text-white hover:border-white/40";
        link.textContent = tx("Åpne Home Assistant ↗", "Open Home Assistant ↗");
        hdr.appendChild(link);
      }
      box.appendChild(hdr);
      if (detailText) {
        const p = document.createElement("p");
        p.className = "mt-1 text-[11px] leading-relaxed opacity-95";
        p.textContent = detailText;
        box.appendChild(p);
      }
    }

    function readMqttFormConfig() {
      return {
        enabled: Boolean(document.getElementById("mqtt-enable-cb")?.checked),
        broker_host: (document.getElementById("mqtt-host-input")?.value || "").trim(),
        broker_port: Number(document.getElementById("mqtt-port-input")?.value || "1883"),
        username: (document.getElementById("mqtt-user-input")?.value || "").trim(),
        password: document.getElementById("mqtt-pass-input")?.value || "",
      };
    }

    function applyDiscoveredMqttDevice(dev) {
      const hostEl = document.getElementById("mqtt-host-input");
      const portEl = document.getElementById("mqtt-port-input");
      const cbEl = document.getElementById("mqtt-enable-cb");
      const userEl = document.getElementById("mqtt-user-input");
      if (hostEl && dev.ip) hostEl.value = String(dev.ip);
      if (portEl) portEl.value = String(dev.mqtt_port || 1883);
      if (cbEl) cbEl.checked = true;
      if (dev.is_homeassistant && !dev.mqtt_open) {
        if (mqWizardEl) mqWizardEl.open = true;
        renderMqttFeedbackBox(
          "warn",
          tx(`Valgte Home Assistant på ${dev.ip}`, `Selected Home Assistant at ${dev.ip}`),
          tx(
            "Home Assistant svarer på webgrensesnittet, men MQTT-port 1883 er ikke åpen ennå. Følg Steg 1 og 2 i veiviseren over for å starte «Mosquitto broker», og klikk deretter «Test tilkobling».",
            "Home Assistant is online, but MQTT port 1883 is not open yet. Follow Step 1 and 2 in the guide above to start 'Mosquitto broker', then click 'Test connection'."
          ),
          dev.ha_web_url
        );
      } else {
        renderMqttFeedbackBox(
          "ok",
          tx(`Fylte inn ${dev.ip}:${dev.mqtt_port || 1883}`, `Filled in ${dev.ip}:${dev.mqtt_port || 1883}`),
          tx(
            "Skriv inn Home Assistant-brukernavn og passord (hvis påkrevd), og klikk «Test tilkobling» eller «Lagre & koble til».",
            "Enter your Home Assistant username and password (if required), then click 'Test connection' or 'Save & connect'."
          ),
          dev.ha_web_url
        );
      }
      if (userEl && !userEl.value.trim()) {
        userEl.focus();
      }
    }

    document.getElementById("mqtt-pass-toggle-btn")?.addEventListener("click", () => {
      const passEl = document.getElementById("mqtt-pass-input");
      const btnEl = document.getElementById("mqtt-pass-toggle-btn");
      if (!passEl || !btnEl) return;
      const showPlain = passEl.type === "password";
      passEl.type = showPlain ? "text" : "password";
      btnEl.textContent = showPlain ? tx("Skjul", "Hide") : tx("Vis", "Show");
    });

    document.getElementById("mqtt-discover-btn")?.addEventListener("click", async () => {
      const btn = document.getElementById("mqtt-discover-btn");
      const panel = document.getElementById("mqtt-discovered-panel");
      if (!btn || !panel) return;
      const origLabel = btn.textContent;
      btn.disabled = true;
      btn.textContent = tx("⏳ Søker på lokalnettet...", "⏳ Scanning LAN...");
      try {
        const res = await apiRequest("/api/admin/mqtt/discover", "POST", {});
        const devices = Array.isArray(res.devices) ? res.devices : [];
        panel.replaceChildren();
        panel.classList.remove("hidden");

        if (!devices.length) {
          const emptyMsg = document.createElement("p");
          emptyMsg.className = "text-xs text-zinc-300";
          emptyMsg.textContent = tx(
            "Fant ingen Home Assistant eller MQTT-broker automatisk på dette subnettet. Hvis den står på et annet VLAN, skriv inn IP-adressen manuelt under og trykk «Test tilkobling».",
            "No Home Assistant or MQTT broker found automatically on this subnet. If it is on another VLAN, enter its IP address below and click 'Test connection'."
          );
          panel.appendChild(emptyMsg);
          return;
        }

        const heading = document.createElement("p");
        heading.className = "text-[11px] font-extrabold text-sky-200";
        heading.textContent = tx(
          `Fant ${devices.length} enhet${devices.length === 1 ? "" : "er"} på lokalnettet:`,
          `Found ${devices.length} device${devices.length === 1 ? "" : "s"} on your local network:`
        );
        panel.appendChild(heading);

        devices.forEach((dev) => {
          const row = document.createElement("div");
          row.className = "flex flex-wrap items-center justify-between gap-2 rounded-xl border border-white/10 bg-zinc-900/90 px-3 py-2";

          const left = document.createElement("div");
          left.className = "min-w-0";
          const title = document.createElement("p");
          title.className = "text-xs font-extrabold text-white";
          const kindLabel = dev.is_homeassistant ? "Home Assistant" : "MQTT Broker";
          const hostSuffix = dev.hostname && dev.hostname !== dev.ip ? ` (${dev.hostname})` : "";
          title.textContent = `${kindLabel} • ${dev.ip}${hostSuffix}`;
          left.appendChild(title);

          const sub = document.createElement("p");
          if (dev.mqtt_open) {
            sub.className = "mt-0.5 text-[11px] font-semibold text-emerald-300";
            sub.textContent = tx(
              `✓ MQTT-broker klar på port ${dev.mqtt_port || 1883}`,
              `✓ MQTT broker ready on port ${dev.mqtt_port || 1883}`
            );
          } else {
            sub.className = "mt-0.5 text-[11px] font-semibold text-amber-300";
            sub.textContent = tx(
              "Home Assistant er oppe – installer «Mosquitto broker» for å åpne port 1883",
              "Home Assistant is online – install 'Mosquitto broker' to open port 1883"
            );
          }
          left.appendChild(sub);
          row.appendChild(left);

          const actions = document.createElement("div");
          actions.className = "flex flex-wrap items-center gap-1.5";
          if (isSafeLocalHttpUrl(dev.ha_web_url)) {
            const openHa = document.createElement("a");
            openHa.href = dev.ha_web_url.trim();
            openHa.target = "_blank";
            openHa.rel = "noopener noreferrer";
            openHa.className = "rounded-lg border border-white/15 bg-zinc-950 px-2.5 py-1 text-[11px] font-bold text-zinc-200 hover:border-white/35 hover:text-white";
            openHa.textContent = tx("Åpne HA ↗", "Open HA ↗");
            actions.appendChild(openHa);
          }
          const useBtn = document.createElement("button");
          useBtn.type = "button";
          useBtn.className = "rounded-lg bg-sky-400 px-3 py-1 text-[11px] font-extrabold text-zinc-950 hover:bg-sky-300";
          useBtn.textContent = tx("Velg denne", "Select");
          useBtn.addEventListener("click", () => applyDiscoveredMqttDevice(dev));
          actions.appendChild(useBtn);

          row.appendChild(actions);
          panel.appendChild(row);
        });

        const hostInput = document.getElementById("mqtt-host-input");
        if (devices.length === 1 && hostInput && !hostInput.value.trim()) {
          applyDiscoveredMqttDevice(devices[0]);
        }
      } catch (err) {
        showToast(err.message, true);
      } finally {
        btn.disabled = false;
        btn.textContent = origLabel;
      }
    });

    document.getElementById("mqtt-test-btn")?.addEventListener("click", async () => {
      const btn = document.getElementById("mqtt-test-btn");
      if (!btn) return;
      const cfg = readMqttFormConfig();
      if (!cfg.broker_host) {
        renderMqttFeedbackBox(
          "warn",
          tx("Mangler IP-adresse eller vertsnavn", "Missing IP address or hostname"),
          tx(
            "Klikk «Søk etter Home Assistant» øverst til høyre for å finne den automatisk, eller skriv inn IP-adressen.",
            "Click 'Scan for Home Assistant' at the top right to find it automatically, or type its IP address."
          ),
          ""
        );
        return;
      }
      const origLabel = btn.textContent;
      btn.disabled = true;
      btn.textContent = tx("⏳ Tester...", "⏳ Testing...");
      try {
        const res = await apiRequest("/api/admin/mqtt/test", "POST", { config: cfg });
        const t = res.test || {};
        if (t.ok) {
          const entCount = Number(t.entity_count || 15);
          renderMqttFeedbackBox(
            "ok",
            tx(
              `✓ Tilkobling til MQTT vellykket (${t.latency_ms || 1} ms)!`,
              `✓ MQTT connection successful (${t.latency_ms || 1} ms)!`
            ),
            tx(
              `Klikk «Lagre & koble til» for å aktivere og publisere alle ${entCount} Midio-kontroller til Home Assistant.`,
              `Click 'Save & connect' to enable and publish all ${entCount} Midio controls to Home Assistant.`
            ),
            t.ha_web_url
          );
        } else if (t.stage === "mqtt_missing_on_ha") {
          if (mqWizardEl) mqWizardEl.open = true;
          renderMqttFeedbackBox(
            "warn",
            tx("Home Assistant funnet, men MQTT-porten er ikke åpen ennå", "Home Assistant found, but MQTT port is closed"),
            t.message || tx("Installer og start «Mosquitto broker» i Home Assistant (se Steg 1 og 2 over).", "Install and start 'Mosquitto broker' in Home Assistant (see Step 1 and 2 above)."),
            t.ha_web_url
          );
        } else if (t.stage === "auth_failed") {
          renderMqttFeedbackBox(
            "err",
            tx("MQTT-broker svarte, men avviste brukernavn eller passord", "MQTT broker rejected username or password"),
            tx(
              "Skriv inn brukernavnet og passordet til en brukerkonto i Home Assistant (Mosquitto bruker Home Assistant sine egne brukere).",
              "Enter the username and password of a Home Assistant user account (Mosquitto authenticates against Home Assistant users)."
            ),
            t.ha_web_url
          );
        } else {
          renderMqttFeedbackBox(
            "err",
            tx("Kunne ikke koble til MQTT-broker", "Could not connect to MQTT broker"),
            t.message || tx("Kontroller IP-adresse, port 1883 og at Home Assistant er slått på.", "Verify IP address, port 1883, and that Home Assistant is running."),
            t.ha_web_url
          );
        }
      } catch (err) {
        renderMqttFeedbackBox("err", tx("Tilkoblingstest feilet", "Connection test failed"), err.message, "");
      } finally {
        btn.disabled = false;
        btn.textContent = origLabel;
      }
    });

    document.getElementById("mqtt-republish-btn")?.addEventListener("click", async () => {
      const btn = document.getElementById("mqtt-republish-btn");
      if (!btn) return;
      btn.disabled = true;
      try {
        const res = await apiRequest("/api/admin/mqtt/republish", "POST", {});
        if (res.mqtt) renderAdminLineInAndMqtt(null, res.mqtt, null);
        const cnt = Number(res.entity_count || 15);
        if (res.republished) {
          showToast(tx(`${cnt} Home Assistant-entiteter synkronisert!`, `${cnt} Home Assistant entities synced!`));
        } else {
          showToast(tx("Ikke tilkoblet MQTT ennå – forsøker å koble til på nytt.", "Not connected to MQTT yet – attempting reconnect."), true);
        }
      } catch (err) {
        showToast(err.message, true);
      } finally {
        btn.disabled = false;
      }
    });

    document.getElementById("mqtt-config-form")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const cfg = readMqttFormConfig();
      if (cfg.broker_host && !cfg.enabled) {
        const cbEl = document.getElementById("mqtt-enable-cb");
        if (cbEl) {
          cbEl.checked = true;
          cfg.enabled = true;
        }
      }
      try {
        const res = await apiRequest("/api/admin/mqtt", "POST", { config: cfg });
        renderAdminLineInAndMqtt(null, res.mqtt, null);
        showToast(tx("Home Assistant & MQTT-innstillinger lagret!", "Home Assistant & MQTT settings saved!"));
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // 6. Synchronized Fleet Audio («Grupper Midio + Kieran» med felles gruppevolum)
    document.getElementById("fleet-group-all-btn")?.addEventListener("click", async () => {
      try {
        const vol = Number(document.getElementById("fleet-group-vol-slider")?.value || "55");
        const res = await apiRequest("/api/player/fleet/group", "POST", { enable: true, group_volume: vol });
        if (res.status) renderStatus(res.status);
        const names = Array.isArray(res.matched_speakers) ? res.matched_speakers.join(", ") : "";
        showToast(
          tx(
            `Synkronisert flåtelyd aktivert (${names || "alle bokser"})!`,
            `Synchronized fleet audio active (${names || "all boxes"})!`
          )
        );
      } catch (err) {
        showToast(err.message, true);
      }
    });

    document.getElementById("fleet-ungroup-btn")?.addEventListener("click", async () => {
      try {
        const res = await apiRequest("/api/player/fleet/group", "POST", { enable: false });
        if (res.status) renderStatus(res.status);
        showToast(tx("Flåtegruppen ble løst opp.", "Fleet group dissolved."));
      } catch (err) {
        showToast(err.message, true);
      }
    });

    let fleetVolTimer = null;
    document.getElementById("fleet-group-vol-slider")?.addEventListener("input", (ev) => {
      const v = Number(ev.target.value);
      const lbl = document.getElementById("fleet-group-vol-label");
      if (lbl) lbl.textContent = `${v}%`;
      if (fleetVolTimer) clearTimeout(fleetVolTimer);
      fleetVolTimer = setTimeout(async () => {
        try {
          const res = await apiRequest("/api/player/fleet/group", "POST", { enable: true, group_volume: v });
          if (res.status) renderStatus(res.status);
        } catch (_e) {}
      }, 140);
    });
  }

  // --- 8. Generasjon: Vinyl-ID, Live Lyrics, 2.1 Subwoofer-delefilter, NAS, USB CD, RTL-SDR DAB+/FM & Fest-Jukebox ---
  let activeLibSubtab = "local";
  let activeNasSection = "recent";
  let activeNasDetail = null; // { kind: 'album' | 'playlist', id: string }
  let liveLyricsState = { sig: "", lines: [], plainLines: [], synced: false, offsetSec: 0, baseElapsedSec: 0, baseClientTs: 0, activeIdx: -1 };

  async function fetchAndRenderLiveLyrics(force = false) {
    const st = lastKnownStatus;
    const box = document.getElementById("fs-lyrics-lines");
    if (!box) return;
    if (!st || !st.playing || ["idle", "podcast", "calibration", "screencast", "video", "miracast"].includes(st.source)) {
      clearChildren(box);
      box.appendChild(el("p", "py-8 text-center text-xs text-zinc-400", tx("Start en låt for å vise synkronisert sangtekst.", "Play a song to view synchronized lyrics.")));
      liveLyricsState.sig = "";
      return;
    }
    const tr = st.track || {};
    const artist = String(tr.artist || "").trim();
    const title = String(tr.title || "").trim();
    const sig = `${st.source}::${artist.toLowerCase()}::${title.toLowerCase()}`;
    if (!force && sig === liveLyricsState.sig) return;
    liveLyricsState.sig = sig;
    liveLyricsState.activeIdx = -1;
    clearChildren(box);
    box.appendChild(el("p", "py-8 text-center text-xs text-zinc-400", tx("Søker etter sangtekst...", "Looking up lyrics...")));

    try {
      const qs = new URLSearchParams({
        artist,
        title,
        album: String(tr.album || ""),
        source: String(st.source || ""),
        duration_sec: String(st.media_duration_sec || 0),
      });
      const res = await apiRequest(`/api/player/lyrics?${qs.toString()}`);
      if (sig !== liveLyricsState.sig) return;
      const lyr = res.lyrics || {};
      liveLyricsState.lines = Array.isArray(lyr.lines) ? lyr.lines : [];
      liveLyricsState.plainLines = Array.isArray(lyr.plain_lines) ? lyr.plain_lines : [];
      liveLyricsState.synced = Boolean(lyr.synced && liveLyricsState.lines.length);
      liveLyricsState.offsetSec = Number(res.lyrics_offset_sec ?? 0);
      liveLyricsState.baseElapsedSec = Number(res.track_elapsed_sec ?? st.track_elapsed_sec ?? 0);
      liveLyricsState.baseClientTs = Date.now();
      const offLbl = document.getElementById("fs-lyr-offset-lbl");
      if (offLbl) offLbl.textContent = `${liveLyricsState.offsetSec >= 0 ? "+" : ""}${liveLyricsState.offsetSec.toFixed(1)}s`;

      clearChildren(box);
      if (!lyr.found || (!liveLyricsState.lines.length && !liveLyricsState.plainLines.length)) {
        box.appendChild(el("p", "py-8 text-center text-xs text-zinc-400", tx("Fant ingen sangtekst for dette sporet.", "No lyrics found for this track.")));
        return;
      }
      if (liveLyricsState.synced) {
        liveLyricsState.lines.forEach((ln, idx) => {
          const p = el("p", "fs-lyric-line cursor-pointer rounded-lg px-2 py-1 text-sm font-semibold text-zinc-500 transition", ln.text);
          p.dataset.lyrIdx = String(idx);
          p.addEventListener("click", async () => {
            if (["library", "nas", "cd", "podcast"].includes(lastKnownStatus?.source)) {
              const curPos = Number(lastKnownStatus?.media_position_sec || 0);
              const delta = Math.round(Number(ln.t) - curPos);
              if (Math.abs(delta) >= 1) {
                const sRes = await apiRequest("/api/player/seek", "POST", { delta_sec: delta }).catch(() => null);
                if (sRes?.status) renderStatus(sRes.status);
              }
            }
          });
          box.appendChild(p);
        });
        tickLiveLyricsHighlight();
      } else {
        liveLyricsState.plainLines.forEach((txt) => {
          box.appendChild(el("p", "px-2 py-0.5 text-sm font-medium text-zinc-200", txt));
        });
      }
    } catch (_e) {}
  }

  function tickLiveLyricsHighlight() {
    if (fsVizMode !== "lyrics" || !liveLyricsState.synced || !liveLyricsState.lines.length) return;
    const modal = document.getElementById("fullscreen-player-modal");
    if (!modal || modal.classList.contains("hidden")) return;
    const runDelta = lastKnownStatus?.playing ? Math.max(0, (Date.now() - liveLyricsState.baseClientTs) / 1000) : 0;
    const elapsed = liveLyricsState.baseElapsedSec + runDelta + liveLyricsState.offsetSec;
    let idx = 0;
    for (let i = 0; i < liveLyricsState.lines.length; i++) {
      if (Number(liveLyricsState.lines[i].t) <= elapsed + 0.18) idx = i;
      else break;
    }
    if (idx === liveLyricsState.activeIdx) return;
    liveLyricsState.activeIdx = idx;
    const box = document.getElementById("fs-lyrics-lines");
    if (!box) return;
    box.querySelectorAll(".fs-lyric-line").forEach((node) => {
      const i = Number(node.dataset.lyrIdx);
      const isCur = i === idx;
      node.className = isCur
        ? "fs-lyric-line is-current cursor-pointer rounded-lg bg-amber-500/15 px-2.5 py-1.5 text-base font-black text-amber-200 transition"
        : "fs-lyric-line cursor-pointer rounded-lg px-2 py-1 text-sm font-semibold text-zinc-500 transition hover:text-zinc-300";
      if (isCur) node.scrollIntoView({ block: "center", behavior: "smooth" });
    });
  }

  function renderCrossoverControls(dsp) {
    const xo = dsp?.crossover;
    if (!xo || typeof xo !== "object") return;
    const enCb = document.getElementById("xover-enable-cb");
    const subSel = document.getElementById("xover-sub-sink-select");
    const freqInp = document.getElementById("xover-freq-input");
    const freqVal = document.getElementById("xover-freq-val");
    const lvlInp = document.getElementById("xover-level-input");
    const lvlVal = document.getElementById("xover-level-val");
    const hpCb = document.getElementById("xover-hp-mains-cb");
    const phBtn = document.getElementById("xover-phase-btn");
    if (enCb) enCb.checked = Boolean(xo.enabled);
    if (subSel && xo.sub_sink_name) {
      if (![...subSel.options].some((o) => o.value === xo.sub_sink_name)) {
        const opt = el("option", "", xo.sub_sink_name);
        opt.value = xo.sub_sink_name;
        subSel.appendChild(opt);
      }
      subSel.value = xo.sub_sink_name;
    }
    if (freqInp && xo.freq_hz != null) freqInp.value = String(xo.freq_hz);
    if (freqVal && xo.freq_hz != null) freqVal.textContent = `${xo.freq_hz} Hz`;
    if (lvlInp && xo.sub_level_db != null) lvlInp.value = String(xo.sub_level_db);
    if (lvlVal && xo.sub_level_db != null) lvlVal.textContent = `${Number(xo.sub_level_db) > 0 ? "+" : ""}${Number(xo.sub_level_db).toFixed(1)} dB`;
    if (hpCb && xo.highpass_mains != null) hpCb.checked = Boolean(xo.highpass_mains);
    if (phBtn) {
      const inv = Boolean(xo.sub_phase_invert);
      phBtn.dataset.invert = inv ? "1" : "0";
      phBtn.textContent = inv ? "180°" : "0°";
    }
  }

  function renderUsbCdView(usbCd) {
    if (!usbCd || typeof usbCd !== "object") return;
    lastUsbCdStateCache = usbCd;
    const hasDrive = Boolean(usbCd.drive_present);
    const hasDisc = Boolean(usbCd.disc_present && usbCd.disc);
    const hasPwrWarn = Boolean(usbCd.power_warning);
    const modelLabel = [usbCd.drive_model, usbCd.device].filter(Boolean).join(" • ") || "/dev/sr0";
    const pwrMsg = tx(
      "USB-strømvarsel: CD-drevet trekker mer strøm ved spinn-opp enn Pi USB-porten leverer (over-current / USB-reset). Koble CD-spilleren via en USB-hub med egen strøm eller 5V Y-kabel, og trykk «Les CD».",
      "USB power warning: The CD drive draws more spin-up current than the Pi USB port supplies (over-current / USB reset). Connect via a powered USB hub or 5V Y-cable, then click 'Read CD'."
    );

    // 0. Oppdater Spatial «Lytt nå» Optisk kort (CD-spiller / DVD-spiller)
    const spCdHeading = document.getElementById("spatial-cd-heading");
    const spCdSub = document.getElementById("spatial-cd-sub");
    const spCdPlayBtn = document.getElementById("spatial-cd-play-btn");
    const spCdDiscSvg = document.getElementById("spatial-cd-disc-svg");
    const dvdSnap = movieState.dvd;
    const hasDvdDisc = Boolean(!hasDisc && dvdSnap?.disc_present && dvdSnap?.disc);
    const dvdProbing = Boolean(!hasDisc && dvdSnap?.probing);
    const dvdActiveNow = Boolean(hasDvdDisc && (dvdSnap?.playing_tv || dvdSnap?.streaming_browser));
    if (spCdDiscSvg) {
      spCdDiscSvg.classList.toggle("cd-disc-spinning", Boolean(usbCd.playing || dvdActiveNow || dvdProbing));
    }
    if (spCdHeading) {
      spCdHeading.textContent = (hasDvdDisc || dvdProbing)
        ? tx("DVD-spiller", "DVD Player")
        : tx("CD-spiller", "CD Player");
    }
    if (spCdSub) {
      if (hasDisc) {
        const d = usbCd.disc;
        const resInfo = usbCd.resume;
        if (usbCd.playing && Number(usbCd.current_track) >= 1) {
          spCdSub.textContent = `${tx("Spiller spor", "Playing track")} ${usbCd.current_track} • ${d.album || "Lyd-CD"}`;
        } else if (resInfo && Number(resInfo.track_num) >= 1) {
          spCdSub.textContent = `${tx("Fortsett Spor", "Resume Track")} ${resInfo.track_num} (${resInfo.mmss || "00:00"})`;
        } else {
          spCdSub.textContent = `${d.artist ? d.artist + " – " : ""}${d.album || "Lyd-CD"}`;
        }
      } else if (hasDvdDisc) {
        const dvdTitleTxt = dvdSnap.disc.title || "DVD-Film";
        spCdSub.textContent = dvdSnap.playing_tv
          ? `${tx("Spiller på TV", "Playing on TV")} • ${dvdTitleTxt}`
          : `${dvdTitleTxt} • ${tx("Klar til avspilling", "Ready to play")}`;
      } else if (dvdProbing) {
        spCdSub.textContent = tx("Leser DVD-plate...", "Reading DVD disc...");
      } else if (usbCd.probing) {
        spCdSub.textContent = tx("Leser CD-plate...", "Reading disc...");
      } else if (hasDrive || dvdSnap?.drive_present) {
        spCdSub.textContent = tx("Klar – sett inn CD eller DVD", "Ready – insert CD or DVD");
      } else {
        spCdSub.textContent = tx("Red Book 16-bit • Kilder", "Red Book 16-bit • Sources");
      }
    }
    if (spCdPlayBtn) {
      const hasResume = Boolean(hasDisc && usbCd.resume && Number(usbCd.resume.track_num) >= 1 && !usbCd.playing);
      const canPlayOptical = Boolean(hasDisc || hasDvdDisc);
      spCdPlayBtn.dataset.discKind = hasDvdDisc ? "dvd" : "cd";
      spCdPlayBtn.dataset.hasResume = hasResume ? "1" : "0";
      spCdPlayBtn.dataset.hasDisc = canPlayOptical ? "1" : "0";
      spCdPlayBtn.title = hasDvdDisc ? tx("Spill DVD på TV", "Play DVD on TV") : tx("Spill CD", "Play CD");
      spCdPlayBtn.classList.toggle("hidden", !canPlayOptical);
      spCdPlayBtn.classList.toggle("flex", canPlayOptical);
    }
    const spCdChevron = document.getElementById("spatial-cd-chevron");
    if (spCdChevron) {
      spCdChevron.classList.toggle("hidden", Boolean(hasDisc || hasDvdDisc));
      spCdChevron.classList.toggle("flex", !(hasDisc || hasDvdDisc));
    }

    // 1. Automatisk hurtigkort på hovedskjermen så snart et USB CD-drev står tilkoblet
    const homeCard = document.getElementById("usb-cd-home-card");
    if (homeCard) {
      homeCard.classList.toggle("hidden", !hasDrive);
      if (hasDrive) {
        const dot = document.getElementById("usb-cd-home-dot");
        const modEl = document.getElementById("usb-cd-home-model");
        const stEl = document.getElementById("usb-cd-home-status");
        const pwEl = document.getElementById("usb-cd-home-power-warn");
        if (dot) {
          dot.className = hasPwrWarn
            ? "h-2.5 w-2.5 rounded-full bg-amber-400"
            : (hasDisc ? "h-2.5 w-2.5 rounded-full bg-emerald-400" : "h-2.5 w-2.5 rounded-full bg-sky-400");
        }
        if (modEl) modEl.textContent = modelLabel;
        if (stEl) {
          if (hasDisc) {
            const d = usbCd.disc;
            stEl.textContent = `${d.artist || "Lyd-CD"} – ${d.album || "Lyd-CD"} (${d.track_count || 0} ${tx("spor", "tracks")})`;
          } else if (hasDvdDisc) {
            stEl.textContent = `${tx("DVD-film i spilleren", "DVD movie in drive")}: ${dvdSnap.disc.title || "DVD-Video"} – ${tx("åpne TV-fanen for å spille av", "open the TV tab to play")}`;
          } else if (dvdProbing) {
            stEl.textContent = tx("Leser DVD-plate...", "Reading DVD disc...");
          } else if (usbCd.probing) {
            stEl.textContent = tx("Leser CD-plate...", "Reading audio CD...");
          } else {
            stEl.textContent = tx("Tilkoblet og klar – sett inn en lyd-CD (eller trykk Les CD)", "Connected & ready – insert an audio CD (or click Read CD)");
          }
        }
        if (pwEl) {
          pwEl.textContent = pwrMsg;
          pwEl.classList.toggle("hidden", !hasPwrWarn);
        }
        document.getElementById("usb-cd-home-play-btn")?.classList.toggle("hidden", !hasDisc);
        document.getElementById("usb-cd-home-share-btn")?.classList.toggle("hidden", !hasDisc);
        document.getElementById("usb-cd-home-rip-btn")?.classList.toggle("hidden", !hasDisc);
        const homeResBtn = document.getElementById("usb-cd-home-resume-btn");
        if (homeResBtn) {
          const resInfo = hasDisc ? usbCd.resume : null;
          if (resInfo && Number(resInfo.track_num) >= 1 && !usbCd.playing) {
            homeResBtn.textContent = `▶ ${tx("Fortsett spor", "Resume track")} ${resInfo.track_num} (${resInfo.mmss || "00:00"})`;
            homeResBtn.classList.remove("hidden");
          } else {
            homeResBtn.classList.add("hidden");
          }
        }
      }
    }

    // 2. Detaljvisning under Bibliotek -> CD-spiller
    const emptyBox = document.getElementById("cd-empty-box");
    const discBox = document.getElementById("cd-disc-box");
    if (emptyBox) {
      emptyBox.classList.toggle("hidden", hasDisc);
      const eTitle = document.getElementById("cd-empty-title");
      const eSub = document.getElementById("cd-empty-sub");
      const ePwr = document.getElementById("cd-empty-power-warn");
      const eAct = document.getElementById("cd-empty-actions");
      if (eTitle) {
        eTitle.textContent = hasDrive
          ? `${tx("USB CD-spiller tilkoblet", "USB CD drive connected")}: ${modelLabel}`
          : tx("USB CD-spiller", "USB CD Player");
      }
      if (eSub) {
        eSub.textContent = hasDrive
          ? tx("Sett inn en lyd-CD i skuffen – Midio slår automatisk opp platen i MusicBrainz.", "Insert an audio CD into the tray – Midio automatically looks up the disc in MusicBrainz.")
          : tx("Koble et USB CD-drev til Raspberry Pi-en og sett inn en lyd-CD.", "Connect a USB CD drive to the Raspberry Pi and insert an audio CD.");
      }
      if (ePwr) {
        ePwr.textContent = pwrMsg;
        ePwr.classList.toggle("hidden", !(hasDrive && hasPwrWarn));
      }
      if (eAct) {
        eAct.classList.toggle("hidden", !hasDrive);
        eAct.classList.toggle("flex", hasDrive);
      }
    }
    if (discBox) discBox.classList.toggle("hidden", !hasDisc);
    if (!hasDisc) return;

    const disc = usbCd.disc;
    const titleEl = document.getElementById("cd-album-title");
    const artEl = document.getElementById("cd-album-artist");
    const covImg = document.getElementById("cd-cover-img");
    if (titleEl) titleEl.textContent = disc.album || "Lyd-CD";
    if (artEl) artEl.textContent = [disc.artist, disc.year, `${disc.track_count || 0} ${tx("spor", "tracks")}`].filter(Boolean).join(" • ");
    if (covImg) {
      covImg.src = disc.artwork_file ? `/artwork/current?v=${encodeURIComponent(disc.artwork_file)}` : "/static/icons/icon-192.png?v=7.9";
    }

    const resBtn = document.getElementById("cd-resume-btn");
    if (resBtn) {
      const resInfo = usbCd.resume;
      if (resInfo && Number(resInfo.track_num) >= 1 && !usbCd.playing) {
        resBtn.textContent = `▶ ${tx("Fortsett spor", "Resume track")} ${resInfo.track_num} (${resInfo.mmss || "00:00"})`;
        resBtn.classList.remove("hidden");
      } else {
        resBtn.classList.add("hidden");
      }
    }

    const shufBtn = document.getElementById("cd-shuffle-btn");
    if (shufBtn) {
      const sOn = Boolean(usbCd.shuffle);
      shufBtn.dataset.shuffle = sOn ? "1" : "0";
      shufBtn.textContent = `🔀 Shuffle: ${sOn ? tx("På", "On") : tx("Av", "Off")}`;
      shufBtn.className = sOn
        ? "rounded-xl border border-amber-400/50 bg-amber-500/20 px-3 py-2 text-xs font-extrabold text-amber-200 transition hover:bg-amber-500/30"
        : "rounded-xl border border-white/15 bg-white/[0.06] px-3 py-2 text-xs font-bold text-zinc-200 transition hover:bg-white/10";
    }

    const repBtn = document.getElementById("cd-repeat-btn");
    if (repBtn) {
      const rMode = String(usbCd.repeat || "off");
      repBtn.dataset.repeat = rMode;
      const rLbl = rMode === "one" ? tx("Spor", "Track") : (rMode === "all" ? tx("Plate", "Disc") : tx("Av", "Off"));
      repBtn.textContent = `🔁 ${tx("Gjenta", "Repeat")}: ${rLbl}`;
      repBtn.className = rMode !== "off"
        ? "rounded-xl border border-sky-400/50 bg-sky-500/20 px-3 py-2 text-xs font-extrabold text-sky-200 transition hover:bg-sky-500/30"
        : "rounded-xl border border-white/15 bg-white/[0.06] px-3 py-2 text-xs font-bold text-zinc-200 transition hover:bg-white/10";
    }

    const rip = usbCd.rip || {};
    const ripBox = document.getElementById("cd-rip-progress-box");
    const ripTxt = document.getElementById("cd-rip-status-txt");
    const ripBar = document.getElementById("cd-rip-progress-bar");
    if (ripBox) ripBox.classList.toggle("hidden", !rip.active);
    if (rip.active) {
      if (ripTxt) ripTxt.textContent = `${tx("Ripper spor", "Ripping track")} ${rip.track_num}/${rip.total_tracks}: ${rip.current_title || ""} (${rip.percent || 0}%)`;
      if (ripBar) ripBar.value = Number(rip.percent || 0);
    }

    const list = document.getElementById("cd-tracks-list");
    if (list && Array.isArray(disc.tracks)) {
      const sig = `${disc.discid}:${disc.tracks.length}`;
      if (list.dataset.sig !== sig) {
        list.dataset.sig = sig;
        clearChildren(list);
        disc.tracks.forEach((tr) => {
          const playThisTrack = async () => {
            try {
              const res = await apiRequest("/api/player/cd/play", "POST", { track_num: tr.num });
              if (res.status) renderStatus(res.status);
            } catch (err) {
              showToast(err.message, true);
            }
          };
          const row = el("div", "flex cursor-pointer items-center justify-between gap-3 rounded-xl border border-white/10 bg-zinc-950/60 px-3 py-2 transition hover:border-amber-400/40 hover:bg-white/[0.04]");
          const left = el("div", "flex min-w-0 items-center gap-3");
          left.appendChild(el("span", "w-6 shrink-0 font-mono text-xs font-bold text-sky-300", String(tr.num).padStart(2, "0")));
          left.appendChild(el("span", "truncate text-xs font-bold text-white", tr.title));
          const mins = Math.floor((tr.duration_sec || 0) / 60);
          const secs = String((tr.duration_sec || 0) % 60).padStart(2, "0");
          const right = el("div", "flex shrink-0 items-center gap-2");
          right.appendChild(el("span", "font-mono text-[11px] text-zinc-400", `${mins}:${secs}`));
          const pBtn = el("button", "rounded-lg bg-amber-500 px-2.5 py-1 text-[11px] font-extrabold text-zinc-950 hover:bg-amber-400", "▶");
          pBtn.type = "button";
          pBtn.addEventListener("click", (ev) => {
            ev.stopPropagation();
            playThisTrack();
          });
          row.addEventListener("click", playThisTrack);
          right.appendChild(pBtn);
          row.appendChild(left);
          row.appendChild(right);
          list.appendChild(row);
        });
      }
    }
  }

  function renderRtlSdrView(rtlsdr) {
    if (!rtlsdr || typeof rtlsdr !== "object") return;
    const dot = document.getElementById("rtlsdr-dongle-dot");
    const stTxt = document.getElementById("rtlsdr-status-text");
    if (dot) {
      dot.className = rtlsdr.dongle_present ? "h-2 w-2 rounded-full bg-emerald-400" : "h-2 w-2 rounded-full bg-zinc-500";
    }
    if (stTxt) {
      stTxt.textContent = rtlsdr.scanning
        ? rtlsdr.scan_progress
        : (rtlsdr.dongle_present ? (rtlsdr.dongle_name || "RTL2832U klar") : tx("Ingen USB RTL-SDR tilkoblet", "No USB RTL-SDR connected"));
    }

    const cfg = rtlsdr.config || {};
    const fmWrap = document.getElementById("rtlsdr-fm-presets");
    if (fmWrap && Array.isArray(cfg.fm_presets)) {
      const fSig = JSON.stringify(cfg.fm_presets);
      if (fmWrap.dataset.sig !== fSig) {
        fmWrap.dataset.sig = fSig;
        clearChildren(fmWrap);
        cfg.fm_presets.forEach((p) => {
          const btn = el("button", "rounded-xl border border-white/10 bg-zinc-900 px-2.5 py-1 text-[11px] font-bold text-zinc-200 hover:border-emerald-400/50", `${p.label} (${p.mhz})`);
          btn.type = "button";
          btn.addEventListener("click", async () => {
            try {
              const res = await apiRequest("/api/player/rtlsdr/fm", "POST", { mhz: p.mhz, label: p.label });
              if (res.status) renderStatus(res.status);
            } catch (err) {
              showToast(err.message, true);
            }
          });
          fmWrap.appendChild(btn);
        });
      }
    }

    const dabWrap = document.getElementById("rtlsdr-dab-list");
    if (dabWrap && Array.isArray(cfg.dab_channels)) {
      const dSig = JSON.stringify(cfg.dab_channels.map((c) => `${c.block}:${c.sid}`));
      if (dabWrap.dataset.sig !== dSig) {
        dabWrap.dataset.sig = dSig;
        clearChildren(dabWrap);
        cfg.dab_channels.forEach((ch) => {
          const btn = el(
            "button",
            "rounded-xl border border-emerald-400/30 bg-emerald-500/10 px-3 py-1.5 text-xs font-extrabold text-emerald-200 hover:bg-emerald-500/20",
            `DAB+ ${ch.label} (${ch.block})`
          );
          btn.type = "button";
          btn.addEventListener("click", async () => {
            try {
              showProgressToast(tx(`Tuner DAB+ ${ch.label}...`, `Tuning DAB+ ${ch.label}...`));
              const res = await apiRequest("/api/player/rtlsdr/dab", "POST", ch);
              if (res.status) renderStatus(res.status);
            } catch (err) {
              showToast(err.message, true);
            }
          });
          dabWrap.appendChild(btn);
        });
      }
    }
  }

  function renderJukeboxHostView(jb) {
    if (!jb || typeof jb !== "object") return;
    const cb = document.getElementById("jukebox-enable-cb");
    const pinBadge = document.getElementById("jukebox-pin-badge");
    const qrWrap = document.getElementById("jukebox-qr-wrap");
    const qrImg = document.getElementById("jukebox-qr-img");
    const qSum = document.getElementById("jukebox-queue-summary");
    const qList = document.getElementById("jukebox-host-queue-list");

    if (cb) cb.checked = Boolean(jb.enabled);
    if (pinBadge) pinBadge.textContent = jb.pin_code ? `PIN ${jb.pin_code}` : tx("Åpen kø", "Open queue");
    if (qrWrap) qrWrap.classList.toggle("hidden", !jb.enabled);
    if (qrImg && jb.enabled && qrImg.dataset.pin !== String(jb.pin_code || "")) {
      qrImg.dataset.pin = String(jb.pin_code || "");
      qrImg.src = `/artwork/jukebox-qr.svg?t=${Date.now()}`;
    }
    const queue = Array.isArray(jb.queue) ? jb.queue : [];
    if (qSum) qSum.textContent = `${queue.length} ${tx("i kø", "queued")}`;
    if (qList) {
      const qSig = JSON.stringify(queue.map((i) => `${i.id}:${i.votes}`));
      if (qList.dataset.sig !== qSig) {
        qList.dataset.sig = qSig;
        clearChildren(qList);
        queue.forEach((it, idx) => {
          const row = el("div", "flex items-center justify-between gap-2 rounded-xl border border-white/10 bg-zinc-900/75 px-3 py-1.5 text-xs");
          row.appendChild(el("span", "truncate font-bold text-zinc-200", `${idx + 1}. ${it.artist ? `${it.artist} – ` : ""}${it.title} (▲${it.votes || 1})`));
          const rmBtn = el("button", "shrink-0 font-bold text-rose-300 hover:underline", "✕");
          rmBtn.type = "button";
          rmBtn.addEventListener("click", async () => {
            const res = await apiRequest("/api/player/queue/remove", "POST", { item_id: it.id }).catch(() => null);
            if (res?.jukebox) renderJukeboxHostView(res.jukebox);
          });
          row.appendChild(rmBtn);
          qList.appendChild(row);
        });
      }
    }
  }

  async function loadNasLibrary(query = "") {
    const grid = document.getElementById("nas-grid");
    const tracksWrap = document.getElementById("nas-tracks-results");
    const detailBox = document.getElementById("nas-album-detail");
    const detailTracks = document.getElementById("nas-detail-tracks");
    const badge = document.getElementById("nas-server-badge");
    if (!grid || !tracksWrap) return;

    try {
      const qs = new URLSearchParams({ section: activeNasSection });
      if (query) qs.set("q", query);
      if (activeNasDetail?.kind === "album") qs.set("album_id", activeNasDetail.id);
      if (activeNasDetail?.kind === "playlist") qs.set("playlist_id", activeNasDetail.id);

      const res = await apiRequest(`/api/player/nas/browse?${qs.toString()}`);
      if (res.smb) renderMusicSmbSummary(res.smb);
      if (badge && res.nas) badge.textContent = res.nas.server_label || "Medieserver";
      clearChildren(grid);
      clearChildren(tracksWrap);

      if (!res.configured) {
        grid.className = "block";
        const box = el(
          "div",
          "flex flex-col items-center gap-3 rounded-2xl border border-dashed border-white/15 p-6 text-center"
        );
        box.appendChild(
          el(
            "p",
            "max-w-md text-xs leading-relaxed text-zinc-400",
            tx(
              "Har du en Navidrome-, Subsonic- eller Jellyfin-server? Koble den til under Innstillinger → Lagring.",
              "Running a Navidrome, Subsonic, or Jellyfin server? Connect it under Settings → Storage."
            )
          )
        );
        const openBtn = el(
          "button",
          "rounded-xl border border-amber-400/45 bg-amber-500/15 px-4 py-2 text-xs font-extrabold text-amber-200 transition hover:bg-amber-500/25",
          tx("Åpne Innstillinger → Lagring", "Open Settings → Storage")
        );
        openBtn.type = "button";
        openBtn.addEventListener("click", () => openAdminSettingsTab("tab-storage"));
        box.appendChild(openBtn);
        grid.appendChild(box);
        detailBox?.classList.add("hidden");
        return;
      }

      if (activeNasDetail) {
        detailBox?.classList.remove("hidden");
        grid.classList.add("hidden");
        const dTitle = document.getElementById("nas-detail-title");
        const dSub = document.getElementById("nas-detail-sub");
        if (dTitle) dTitle.textContent = res.album_title || res.playlist_name || activeNasDetail.title || "Album";
        if (dSub) dSub.textContent = res.album_artist || activeNasDetail.sub || "";
        if (detailTracks) {
          clearChildren(detailTracks);
          (res.tracks || []).forEach((tr, idx) => {
            const row = el("div", "flex items-center justify-between gap-3 rounded-xl border border-white/10 bg-zinc-950/65 px-3 py-2");
            row.appendChild(el("span", "truncate text-xs font-bold text-white", `${tr.track_num || idx + 1}. ${tr.title}`));
            const pBtn = el("button", "rounded-lg bg-amber-500 px-2.5 py-1 text-[11px] font-extrabold text-zinc-950 hover:bg-amber-400", "▶");
            pBtn.type = "button";
            pBtn.addEventListener("click", async () => {
              const payload = activeNasDetail.kind === "album"
                ? { album_id: activeNasDetail.id, start_index: idx }
                : { playlist_id: activeNasDetail.id, start_index: idx };
              const pRes = await apiRequest("/api/player/nas/play", "POST", payload);
              if (pRes.status) renderStatus(pRes.status);
            });
            row.appendChild(pBtn);
            detailTracks.appendChild(row);
          });
        }
        return;
      }

      detailBox?.classList.add("hidden");
      grid.className = "grid grid-cols-2 gap-3 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-6";
      const cards = activeNasSection === "playlists" ? (res.playlists || []) : (res.albums || []);
      cards.forEach((c) => {
        const card = el("button", "group flex flex-col overflow-hidden rounded-2xl border border-white/10 bg-zinc-950/70 p-2.5 text-left transition hover:border-amber-400/50");
        card.type = "button";
        const img = document.createElement("img");
        img.src = c.cover_url || "/static/icons/icon-192.png?v=7.9";
        img.alt = c.name || "";
        img.loading = "lazy";
        img.className = "aspect-square w-full rounded-xl border border-white/10 object-cover";
        card.appendChild(img);
        card.appendChild(el("p", "mt-2 w-full truncate text-xs font-extrabold text-white", c.name || "Album"));
        card.appendChild(el("p", "w-full truncate text-[11px] text-zinc-400", c.artist || `${c.song_count || 0} spor`));
        card.addEventListener("click", () => {
          activeNasDetail = {
            kind: activeNasSection === "playlists" ? "playlist" : "album",
            id: c.id,
            title: c.name,
            sub: c.artist || "",
          };
          loadNasLibrary("");
        });
        grid.appendChild(card);
      });

      (res.tracks || []).forEach((tr) => {
        const row = el("div", "flex items-center justify-between gap-3 rounded-xl border border-white/10 bg-zinc-950/65 px-3 py-2");
        row.appendChild(el("span", "truncate text-xs font-bold text-white", `${tr.artist} – ${tr.title}`));
        const pBtn = el("button", "rounded-lg bg-amber-500 px-3 py-1 text-[11px] font-extrabold text-zinc-950 hover:bg-amber-400", "▶");
        pBtn.type = "button";
        pBtn.addEventListener("click", async () => {
          const pRes = await apiRequest("/api/player/nas/play", "POST", tr);
          if (pRes.status) renderStatus(pRes.status);
        });
        row.appendChild(pBtn);
        tracksWrap.appendChild(row);
      });
    } catch (err) {
      showToast(err.message, true);
    }
  }

  function renderAdminMediaScan(ms) {
    if (!ms || typeof ms !== "object") return;
    const sel = document.getElementById("admin-media-scan-interval");
    if (sel && ms.interval_mode) {
      sel.value = ms.interval_mode;
    }
    const badge = document.getElementById("admin-media-scan-badge");
    if (badge) {
      const abScan = ms.audiobooks || {};
      const muScan = ms.music || {};
      const isScanning = Boolean(abScan.scanning || muScan.scanning);
      if (isScanning) {
        const progPart = abScan.total > 0 ? ` (${abScan.processed || 0}/${abScan.total})` : "";
        badge.textContent = `${tx("Skanner nå", "Scanning")}${progPart}...`;
        badge.className = "self-start rounded-full border border-amber-400/45 bg-amber-500/15 px-3 py-1 font-mono text-[11px] font-bold text-amber-200 sm:self-center";
      } else {
        const ts = Number(ms.last_scan_ts || abScan.last_scan_ts || 0);
        const booksCnt = Number(abScan.books_count || 0);
        if (ts > 0) {
          const dt = new Date(ts * 1000);
          const hhmm = dt.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
          badge.textContent = `${tx("Sist skannet", "Last scan")}: ${hhmm} • ${booksCnt} ${tx("lydbøker", "audiobooks")}`;
        } else {
          badge.textContent = tx("Klar", "Ready");
        }
        badge.className = "self-start rounded-full border border-emerald-400/35 bg-emerald-500/15 px-3 py-1 font-mono text-[11px] font-bold text-emerald-200 sm:self-center";
      }
    }
  }

  function renderAdminEighthGen(data) {
    if (!data || typeof data !== "object") return;
    const vidCb = document.getElementById("vinyl-id-enable-cb");
    if (vidCb && data.vinyl_id) vidCb.checked = Boolean(data.vinyl_id.enabled);

    if (data.media_scan) {
      renderAdminMediaScan(data.media_scan);
    }

    if (data.nas_music) {
      const n = data.nas_music;
      const nCb = document.getElementById("nas-enable-cb");
      const nProv = document.getElementById("nas-provider-select");
      const nUrl = document.getElementById("nas-url-input");
      const nUser = document.getElementById("nas-user-input");
      const nBadge = document.getElementById("nas-admin-status-badge");
      if (nCb) nCb.checked = Boolean(n.enabled);
      if (nProv && n.provider) nProv.value = n.provider;
      if (nUrl && n.base_url != null) nUrl.value = n.base_url;
      if (nUser && n.username != null) nUser.value = n.username;
      if (nBadge) nBadge.textContent = n.enabled && n.base_url ? tx("Aktiv", "Active") : tx("Av", "Off");
    }
    if (data.music_smb) {
      renderMusicSmbSummary(data.music_smb);
    }
    if (data.audiobook_nas) {
      renderAudiobookNasSummary(data.audiobook_nas);
    }
    if (data.squeezelite) {
      const sqCb = document.getElementById("sq-enable-cb");
      const sqSrv = document.getElementById("sq-server-input");
      if (sqCb) sqCb.checked = Boolean(data.squeezelite.enabled);
      if (sqSrv && data.squeezelite.server_host != null) sqSrv.value = data.squeezelite.server_host;
    }
    if (data.usb_cd?.config) {
      const cSel = document.getElementById("cd-auto-action-select");
      const cEj = document.getElementById("cd-auto-eject-cb");
      if (cSel && data.usb_cd.config.auto_action) cSel.value = data.usb_cd.config.auto_action;
      if (cEj && data.usb_cd.config.auto_eject_after_rip != null) cEj.checked = Boolean(data.usb_cd.config.auto_eject_after_rip);
    }
    if (data.rtlsdr?.config) {
      const rc = data.rtlsdr.config;
      const fbCb = document.getElementById("rtlsdr-fallback-cb");
      const fbMode = document.getElementById("rtlsdr-fb-mode-select");
      const fbBlk = document.getElementById("rtlsdr-fb-dab-block");
      const fbMhz = document.getElementById("rtlsdr-fb-fm-mhz");
      if (fbCb && rc.auto_fallback_enabled != null) fbCb.checked = Boolean(rc.auto_fallback_enabled);
      if (fbMode && rc.fallback_mode) fbMode.value = rc.fallback_mode;
      if (fbBlk && rc.fallback_dab_block) fbBlk.value = rc.fallback_dab_block;
      if (fbMhz && rc.fallback_fm_mhz != null) fbMhz.value = String(rc.fallback_fm_mhz);
    }
  }

  function syncEighthGenLiveStatus(status) {
    if (!status || typeof status !== "object") return;
    const vidBtn = document.getElementById("fs-vinyl-id-btn");
    if (vidBtn) vidBtn.classList.toggle("hidden", !(status.playing && status.source === "line_in"));

    if (status.dsp) renderCrossoverControls(status.dsp);
    if (status.usb_cd) renderUsbCdView(status.usb_cd);
    if (status.rtlsdr) renderRtlSdrView(status.rtlsdr);
    if (status.jukebox) renderJukeboxHostView(status.jukebox);
    if (status.vinyl_studio) renderVinylStudioView(status.vinyl_studio);
    if (status.atmosphere) renderAtmosphereView(status.atmosphere);
    if (status.follow_me) renderFollowMeView(status.follow_me);
    renderLiveAnnouncementBanner(status.announcement_banner || null);

    if (status.track_elapsed_sec != null) {
      liveLyricsState.baseElapsedSec = Number(status.track_elapsed_sec);
      liveLyricsState.baseClientTs = Date.now();
    }
    if (fsVizMode === "lyrics") {
      fetchAndRenderLiveLyrics(false);
    }
  }

  function switchLibrarySubtab(tab) {
    activeLibSubtab = ["local", "nas", "cd", "dab", "vinyl"].includes(tab) ? tab : "local";
    document.querySelectorAll(".lib-subtab-btn").forEach((b) => {
      const act = b.getAttribute("data-lib-subtab") === activeLibSubtab;
      b.className = act
        ? "lib-subtab-btn rounded-full bg-white/15 px-3.5 py-1.5 text-xs font-extrabold text-white shadow"
        : "lib-subtab-btn rounded-full px-3.5 py-1.5 text-xs font-bold text-zinc-300 hover:text-white";
    });
    document.getElementById("lib-pane-local")?.classList.toggle("hidden", activeLibSubtab !== "local");
    document.getElementById("lib-pane-nas")?.classList.toggle("hidden", activeLibSubtab !== "nas");
    document.getElementById("lib-pane-cd")?.classList.toggle("hidden", activeLibSubtab !== "cd");
    document.getElementById("lib-pane-dab")?.classList.toggle("hidden", activeLibSubtab !== "dab");
    document.getElementById("lib-pane-vinyl")?.classList.toggle("hidden", activeLibSubtab !== "vinyl");
    document.getElementById("lib-search-wrap")?.classList.toggle("hidden", activeLibSubtab === "cd" || activeLibSubtab === "dab" || activeLibSubtab === "vinyl");
    if (activeLibSubtab === "nas") loadNasLibrary(document.getElementById("library-search")?.value?.trim() || "");
  }

  let dismissedBannerId = "";

  function renderLiveAnnouncementBanner(banner) {
    const wrap = document.getElementById("live-announcement-banner");
    if (!wrap) return;
    if (!banner || !banner.message || banner.id === dismissedBannerId) {
      wrap.classList.add("hidden");
      wrap.classList.remove("flex");
      return;
    }
    const tEl = document.getElementById("live-announcement-title");
    const mEl = document.getElementById("live-announcement-msg");
    if (tEl) tEl.textContent = banner.title || "KUNNGJØRING";
    if (mEl) mEl.textContent = banner.message;
    wrap.dataset.bannerId = banner.id || "";
    wrap.classList.remove("hidden");
    wrap.classList.add("flex");
  }

  function renderVinylStudioView(vs) {
    if (!vs || typeof vs !== "object") return;
    const dot = document.getElementById("vstudio-status-dot");
    const badge = document.getElementById("vstudio-input-badge");
    const listenBtn = document.getElementById("vstudio-listen-btn");
    const startBtn = document.getElementById("vstudio-start-btn");
    const stopBtn = document.getElementById("vstudio-stop-btn");
    const noUsbHint = document.getElementById("vstudio-no-usb-hint");
    const openLibBtn = document.getElementById("vstudio-open-lib-btn");
    const stateEl = document.getElementById("vstudio-live-state");
    const dbEl = document.getElementById("vstudio-dbfs-label");
    const active = Boolean(vs.active);
    const inputAvail = Boolean(vs.input_available);
    const isLineInPlaying = Boolean(lastKnownStatus?.playing && lastKnownStatus?.source === "line_in");

    if (dot) {
      dot.className = active
        ? (vs.waiting_for_needle ? "h-2.5 w-2.5 animate-pulse rounded-full bg-amber-400" : "h-2.5 w-2.5 animate-pulse rounded-full bg-rose-500")
        : (inputAvail ? "h-2.5 w-2.5 rounded-full bg-emerald-400" : "h-2.5 w-2.5 rounded-full bg-zinc-500");
    }
    if (badge) badge.textContent = vs.input_name || tx("Ingen USB Line-In", "No USB Line-In");
    if (noUsbHint) noUsbHint.classList.toggle("hidden", inputAvail);

    if (listenBtn) {
      listenBtn.disabled = !inputAvail && !isLineInPlaying;
      listenBtn.textContent = isLineInPlaying
        ? tx("🔊 Spiller i huset (Stopp)", "🔊 Playing in house (Stop)")
        : tx("🔊 Lytt direkte i huset", "🔊 Listen live in house");
      listenBtn.className = isLineInPlaying
        ? "rounded-xl border border-emerald-400/50 bg-emerald-500/20 px-3.5 py-2 text-xs font-extrabold text-emerald-200 transition hover:bg-emerald-500/30"
        : "rounded-xl border border-purple-400/40 bg-purple-500/15 px-3.5 py-2 text-xs font-extrabold text-purple-200 transition hover:bg-purple-500/25 disabled:opacity-40";
    }
    if (startBtn) startBtn.disabled = !inputAvail;
    startBtn?.classList.toggle("hidden", active);
    stopBtn?.classList.toggle("hidden", !active);

    const hasSavedTracks = Array.isArray(vs.tracks) && vs.tracks.length > 0;
    if (openLibBtn) {
      openLibBtn.classList.toggle("hidden", !hasSavedTracks);
    }

    const lvl = Number(vs.level_dbfs ?? -90);
    if (dbEl) dbEl.textContent = `${lvl.toFixed(1)} dBFS`;
    if (stateEl) {
      if (active && vs.waiting_for_needle) {
        stateEl.textContent = tx("Venter på at stiften senkes på platen...", "Waiting for needle drop...");
      } else if (active) {
        stateEl.textContent = `${tx("Tar opp spor", "Recording track")} ${vs.current_track_num} (${vs.current_track_sec || 0}s) → FLAC`;
      } else if (vs.last_error) {
        stateEl.textContent = trB(vs.last_error);
      } else if (hasSavedTracks) {
        stateEl.textContent = `${tx("Ferdig lagret i Bibliotek", "Saved to Library")}: ${vs.tracks.length} ${tx("FLAC-spor", "FLAC tracks")}`;
      } else {
        stateEl.textContent = tx(
          "Klar – trykk Start opptak og senk stiften (du kan lytte samtidig)",
          "Ready – press Start Recording and drop the needle (listen along anytime)"
        );
      }
    }

    const cv = document.getElementById("vstudio-meter-canvas");
    if (cv && cv.getContext) {
      const ctx = cv.getContext("2d");
      const w = cv.width;
      const h = cv.height;
      ctx.clearRect(0, 0, w, h);
      const pct = Math.max(0, Math.min(1, (lvl + 65) / 65));
      const grad = ctx.createLinearGradient(0, 0, w, 0);
      grad.addColorStop(0, "#a855f7");
      grad.addColorStop(0.7, "#34d399");
      grad.addColorStop(1, "#f59e0b");
      ctx.fillStyle = grad;
      ctx.fillRect(0, 0, Math.round(w * pct), h);
      const thrX = Math.round(w * Math.max(0, Math.min(1, (Number(vs.split_threshold_dbfs ?? -38) + 65) / 65)));
      ctx.fillStyle = "rgba(255,255,255,0.65)";
      ctx.fillRect(thrX, 0, 2, h);
    }

    const list = document.getElementById("vstudio-tracks-list");
    if (list && Array.isArray(vs.tracks)) {
      const sig = vs.tracks.map((t) => `${t.num}:${t.title}:${t.identified}:${t.path || ""}`).join("|");
      if (list.dataset.sig !== sig) {
        list.dataset.sig = sig;
        clearChildren(list);
        vs.tracks.forEach((tr) => {
          const row = el("div", "glass-card flex items-center justify-between gap-2 rounded-xl px-3 py-2 text-xs");
          const left = el("div", "flex min-w-0 items-center gap-2.5");
          left.appendChild(el("span", "font-mono font-bold text-purple-300", String(tr.num).padStart(2, "0")));
          left.appendChild(el("span", "truncate font-bold text-white", `${tr.artist} – ${tr.title}`));
          const right = el("div", "flex shrink-0 items-center gap-1.5");
          const tag = el(
            "span",
            tr.identified
              ? "shrink-0 rounded-full border border-emerald-400/30 bg-emerald-500/20 px-2 py-0.5 font-mono text-[10px] font-bold text-emerald-300"
              : "shrink-0 rounded-full border border-white/10 bg-white/10 px-2 py-0.5 font-mono text-[10px] font-bold text-zinc-300",
            tr.identified ? "Vinyl-ID FLAC" : "FLAC"
          );
          right.appendChild(tag);
          if (tr.path) {
            const playTrBtn = el(
              "button",
              "rounded-lg bg-amber-500 px-2.5 py-1 text-[10px] font-extrabold text-zinc-950 shadow hover:bg-amber-400",
              tx("▶ Spill", "▶ Play")
            );
            playTrBtn.type = "button";
            playTrBtn.addEventListener("click", async () => {
              try {
                const res = await apiRequest("/api/player/library/play", "POST", {
                  path: tr.path,
                  title: tr.title,
                  artist: tr.artist,
                  album: tr.album,
                  duration_sec: tr.duration_sec || 0,
                });
                if (res.status) renderStatus(res.status);
              } catch (err) {
                showToast(err.message, true);
              }
            });
            right.appendChild(playTrBtn);
          }
          row.appendChild(left);
          row.appendChild(right);
          list.appendChild(row);
        });
      }
    }
  }

  let activeSoundPopoverTab = "atm";

  function switchSoundPopoverTab(tabId) {
    activeSoundPopoverTab = tabId === "eq" ? "eq" : "atm";
    document.getElementById("sound-pane-eq")?.classList.toggle("hidden", activeSoundPopoverTab !== "eq");
    document.getElementById("sound-pane-atm")?.classList.toggle("hidden", activeSoundPopoverTab !== "atm");
    document.querySelectorAll(".sound-tab-btn").forEach((btn) => {
      const act = btn.getAttribute("data-sound-tab") === activeSoundPopoverTab;
      btn.className = act
        ? "sound-tab-btn rounded-xl bg-amber-500 py-1.5 text-xs font-extrabold text-zinc-950 shadow"
        : "sound-tab-btn rounded-xl py-1.5 text-xs font-bold text-zinc-300 transition hover:bg-white/[0.07] hover:text-white";
    });
    const sndPop = document.getElementById("sound-popover");
    if (sndPop) {
      sndPop.scrollTop = 0;
    }
  }

  let latestAtmosphereState = null;

  function getMoodDisplayLabel(moodId) {
    const map = {
      fireplace: tx("Lun peis", "Fireside"),
      rain_calm: tx("Kystregn", "Coastal Rain"),
      night_forest: tx("Nattskog", "Night Forest"),
      vinyl_lounge: tx("Vinyl & Lounge", "Vinyl & Lounge"),
      album_glow: tx("Følg musikken", "Follow Music"),
      party_pulse: tx("Fest & Rytme", "Party & Rhythm"),
    };
    return map[moodId] || tx("Stemning", "Mood");
  }

  function resolveEffectiveMoodId(atm) {
    const rawMood = String(atm?.active_mood || atm?.config?.active_mood || "off");
    if (rawMood && rawMood !== "off") return rawMood;
    const ss = atm?.soundscape || {};
    if (ss.active && ss.mode && ss.mode !== "off") {
      const ssMap = {
        fireplace: "fireplace",
        coastal_rain: "rain_calm",
        night_forest: "night_forest",
        vinyl_warmth: "vinyl_lounge",
      };
      return ssMap[ss.mode] || "off";
    }
    return "off";
  }

  function syncHaProfileSecurityLink(rawUrl) {
    const link = document.getElementById("ha-lights-profile-link");
    if (!link) return;
    let val = (rawUrl || "").trim().replace(/\/+$/, "");
    if (val && !/^https?:\/\//i.test(val)) val = `http://${val}`;
    if (/^https?:\/\/(?:\d{1,3}\.){3}\d{1,3}(?::\d{1,5})?$/i.test(val)) {
      link.href = `${val}/profile/security`;
      link.classList.remove("hidden");
    } else {
      link.classList.add("hidden");
    }
  }

  function renderAtmosphereView(atm) {
    if (!atm || typeof atm !== "object") return;
    latestAtmosphereState = atm;
    const pal = Array.isArray(atm.palette) && atm.palette.length >= 3 ? atm.palette : ["#f59e0b", "#fbbf24", "#38bdf8"];
    ["atm-dot-0", "atm-dot-1", "atm-dot-2"].forEach((id, idx) => {
      document.getElementById(id)?.setAttribute("fill", pal[idx] || "#f59e0b");
    });
    ["mood-album-sw-0", "mood-album-sw-1"].forEach((id, idx) => {
      const el = document.getElementById(id);
      if (el) el.style.backgroundColor = pal[idx === 0 ? 0 : 2] || "#f59e0b";
    });

    const ss = atm.soundscape || {};
    const curMode = ss.mode || "off";
    const ssActive = Boolean(ss.active && curMode !== "off");
    const activeMood = resolveEffectiveMoodId(atm);
    const anyMoodActive = activeMood !== "off" || ssActive;

    const sndDot = document.getElementById("sound-active-dot");
    if (sndDot) {
      sndDot.classList.toggle("hidden", !anyMoodActive);
      sndDot.style.backgroundColor = pal[0] || "#34d399";
    }
    const moodDot = document.getElementById("mood-active-dot");
    if (moodDot) {
      moodDot.classList.toggle("hidden", !anyMoodActive);
      moodDot.style.backgroundColor = pal[0] || "#fbbf24";
    }
    const moodLbl = document.getElementById("mood-btn-label");
    if (moodLbl) {
      moodLbl.textContent = activeMood !== "off" ? getMoodDisplayLabel(activeMood) : tx("Stemning", "Mood");
    }
    document.getElementById("mood-off-btn")?.classList.toggle("hidden", !anyMoodActive);

    document.querySelectorAll(".mood-preset-card").forEach((card) => {
      const mid = card.getAttribute("data-mood-id") || "";
      const isAct = mid === activeMood;
      card.setAttribute("aria-pressed", isAct ? "true" : "false");
      card.className = isAct
        ? "mood-preset-card group flex flex-col items-start rounded-2xl border-2 border-amber-400 bg-amber-500/20 p-2.5 text-left shadow-lg transition"
        : "mood-preset-card group flex flex-col items-start rounded-2xl border border-white/10 bg-white/[0.04] p-2.5 text-left transition hover:border-amber-400/50 hover:bg-white/[0.08]";
    });

    document.querySelectorAll(".ss-mode-btn").forEach((btn) => {
      const act = btn.getAttribute("data-ss-mode") === curMode;
      const isSpan2 = btn.getAttribute("data-ss-mode") === "vinyl_warmth";
      const spanCls = isSpan2 ? " col-span-2 sm:col-span-2" : "";
      btn.className = act
        ? `ss-mode-btn${spanCls} rounded-xl bg-amber-500 px-2.5 py-2 text-[11px] font-extrabold text-zinc-950 shadow`
        : `ss-mode-btn${spanCls} rounded-xl border border-white/10 bg-white/[0.05] px-2.5 py-2 text-[11px] font-bold text-zinc-200 hover:bg-white/10`;
    });
    const volSl = document.getElementById("ss-vol-slider");
    const volLbl = document.getElementById("ss-vol-label");
    if (volSl && document.activeElement !== volSl && ss.volume_pct != null) {
      volSl.value = String(ss.volume_pct);
    }
    if (volLbl && ss.volume_pct != null) volLbl.textContent = `${ss.volume_pct}%`;
    const moodSsSl = document.getElementById("mood-ss-vol-slider");
    const moodSsLbl = document.getElementById("mood-ss-vol-label");
    if (moodSsSl && document.activeElement !== moodSsSl && ss.volume_pct != null) {
      moodSsSl.value = String(ss.volume_pct);
    }
    if (moodSsLbl && ss.volume_pct != null) moodSsLbl.textContent = `${ss.volume_pct}%`;

    const cfg = atm.config || {};
    const colorLightsMode = cfg.color_lights_mode === "calm" ? "calm" : "pulse";
    const whiteLightsMode = cfg.white_lights_mode === "pulse" ? "pulse" : "calm";
    document.querySelectorAll("[data-color-lights-mode]").forEach((btn) => {
      const isAct = btn.getAttribute("data-color-lights-mode") === colorLightsMode;
      btn.setAttribute("aria-pressed", isAct ? "true" : "false");
      btn.className = isAct
        ? "rounded-lg bg-amber-500 px-2.5 py-1 text-[10.5px] font-extrabold text-zinc-950 shadow transition"
        : "rounded-lg px-2.5 py-1 text-[10.5px] font-bold text-zinc-300 transition hover:text-white";
    });
    document.querySelectorAll("[data-white-lights-mode]").forEach((btn) => {
      const isAct = btn.getAttribute("data-white-lights-mode") === whiteLightsMode;
      btn.setAttribute("aria-pressed", isAct ? "true" : "false");
      btn.className = isAct
        ? "rounded-lg bg-amber-500 px-2.5 py-1 text-[10.5px] font-extrabold text-zinc-950 shadow transition"
        : "rounded-lg px-2.5 py-1 text-[10.5px] font-bold text-zinc-300 transition hover:text-white";
    });
    const wEn = document.getElementById("atm-wled-enable-cb");
    const wHost = document.getElementById("atm-wled-host-input");
    const wLeds = document.getElementById("atm-wled-leds-input");
    const wTopic = document.getElementById("atm-mqtt-topic-input");
    const wBass = document.getElementById("atm-wled-bass-cb");
    if (wEn && document.activeElement !== wEn) wEn.checked = Boolean(cfg.wled_enabled);
    if (wHost && document.activeElement !== wHost && cfg.wled_host != null) wHost.value = cfg.wled_host;
    if (wLeds && document.activeElement !== wLeds && cfg.wled_led_count != null) wLeds.value = String(cfg.wled_led_count);
    if (wTopic && document.activeElement !== wTopic && cfg.mqtt_light_topic != null) wTopic.value = cfg.mqtt_light_topic;
    if (wBass && document.activeElement !== wBass && cfg.wled_bass_reactive != null) wBass.checked = Boolean(cfg.wled_bass_reactive);

    // Philips Hue Bridge tilstand & romliste
    const hue = atm.hue || {};
    const huePaired = Boolean(hue.paired || cfg.hue_paired);
    const hueBadge = document.getElementById("atm-hue-status-badge");
    if (hueBadge) {
      if (huePaired) {
        const bName = hue.bridge_ip || hue.bridge_name || "Hue";
        hueBadge.textContent = hue.enabled ? `● ${bName}` : `${tx("Paret", "Paired")} (${bName})`;
        hueBadge.className = hue.enabled
          ? "rounded-full border border-emerald-400/45 bg-emerald-500/15 px-2 py-0.5 font-mono text-[10px] font-bold text-emerald-200"
          : "rounded-full border border-amber-400/35 bg-amber-500/15 px-2 py-0.5 font-mono text-[10px] font-bold text-amber-200";
      } else {
        hueBadge.textContent = tx("Ikke tilkoblet", "Not connected");
        hueBadge.className = "rounded-full border border-white/10 bg-white/[0.06] px-2 py-0.5 font-mono text-[10px] font-bold text-zinc-400";
      }
    }
    document.getElementById("atm-hue-setup-box")?.classList.toggle("hidden", huePaired);
    document.getElementById("atm-hue-controls-box")?.classList.toggle("hidden", !huePaired);
    document.getElementById("atm-hue-unpair-btn")?.classList.toggle("hidden", !huePaired);

    const hueIpInp = document.getElementById("atm-hue-ip-input");
    if (hueIpInp && document.activeElement !== hueIpInp && (hue.bridge_ip || cfg.hue_bridge_ip)) {
      hueIpInp.value = hue.bridge_ip || cfg.hue_bridge_ip || "";
    }
    const hueEnCb = document.getElementById("atm-hue-enable-cb");
    if (hueEnCb && document.activeElement !== hueEnCb) {
      hueEnCb.checked = Boolean(hue.enabled ?? cfg.hue_enabled);
    }
    const hueBriSl = document.getElementById("atm-hue-bri-slider");
    const hueBriLbl = document.getElementById("atm-hue-bri-label");
    const ha = atm.ha || {};
    const haPaired = Boolean(ha.paired || cfg.ha_paired);
    const haSelectedIds = Array.isArray(ha.entity_ids) ? ha.entity_ids : (Array.isArray(cfg.ha_entity_ids) ? cfg.ha_entity_ids : []);
    const briVal = Number(haPaired ? (ha.brightness_pct ?? hue.brightness_pct ?? 65) : (hue.brightness_pct ?? cfg.hue_brightness_pct ?? 65));
    if (hueBriSl && document.activeElement !== hueBriSl) {
      hueBriSl.value = String(briVal);
    }
    if (hueBriLbl) hueBriLbl.textContent = `${briVal}%`;
    const moodBriSl = document.getElementById("mood-light-bri-slider");
    const moodBriLbl = document.getElementById("mood-light-bri-label");
    if (moodBriSl && document.activeElement !== moodBriSl) {
      moodBriSl.value = String(briVal);
    }
    if (moodBriLbl) moodBriLbl.textContent = `${briVal}%`;

    // Statuslinje i Stemningspanelet + visuell Home Assistant-lysvelger i Smarthjem-fanen
    const toggleWrap = document.getElementById("mood-lights-toggle-wrap");
    const masterCb = document.getElementById("mood-lights-master-cb");
    const statusTxt = document.getElementById("mood-lights-status-text");
    const emptyTxt = document.getElementById("mood-lights-empty-text");
    const setupBtn = document.getElementById("mood-open-lights-setup-btn");
    const anyPaired = Boolean((haPaired && haSelectedIds.length > 0) || huePaired || cfg.wled_enabled);

    if (toggleWrap && emptyTxt && setupBtn) {
      toggleWrap.classList.toggle("hidden", !anyPaired);
      toggleWrap.classList.toggle("inline-flex", anyPaired);
      emptyTxt.classList.toggle("hidden", anyPaired);
      if (anyPaired) {
        const lightsOn = Boolean((haPaired && ha.enabled) || (huePaired && hue.enabled) || cfg.wled_enabled);
        if (masterCb && document.activeElement !== masterCb) masterCb.checked = lightsOn;
        const parts = [];
        if (haPaired && haSelectedIds.length > 0) {
          const allHaLights = Array.isArray(ha.lights) ? ha.lights : [];
          const pickedNames = haSelectedIds.map((eid) => {
            const hit = allHaLights.find((x) => x.entity_id === eid);
            return hit?.name || eid.replace(/^light\./, "");
          });
          if (pickedNames.length <= 2) {
            parts.push(pickedNames.join(", "));
          } else {
            parts.push(`${pickedNames.slice(0, 2).join(", ")} +${pickedNames.length - 2}`);
          }
        }
        if (huePaired && hue.enabled) {
          parts.push(hue.group_name ? `Hue (${hue.group_name})` : "Hue");
        }
        if (cfg.wled_enabled) parts.push("WLED");
        if (statusTxt) statusTxt.textContent = `${tx("Lys", "Lights")}: ${parts.join(" + ")}`;
        setupBtn.textContent = tx("Endre lys →", "Edit lights →");
      } else {
        setupBtn.textContent = tx("💡 Koble til lys →", "💡 Connect lights →");
      }
    }

    const haBadge = document.getElementById("ha-lights-status-badge");
    const haUrlInp = document.getElementById("ha-lights-url-input");
    const haTokInp = document.getElementById("ha-lights-token-input");
    const haTestBtn = document.getElementById("ha-lights-test-btn");
    const haRefBtn = document.getElementById("ha-lights-refresh-btn");
    const haUnpBtn = document.getElementById("ha-lights-unpair-btn");
    const haPickerWrap = document.getElementById("ha-lights-picker-wrap");
    const haEnCb = document.getElementById("ha-lights-enable-cb");
    const haGrid = document.getElementById("ha-lights-chips-grid");

    if (haUrlInp && document.activeElement !== haUrlInp && (ha.url || cfg.ha_url)) {
      haUrlInp.value = ha.url || cfg.ha_url || "";
      syncHaProfileSecurityLink(haUrlInp.value);
    }
    if (haTokInp && document.activeElement !== haTokInp) {
      haTokInp.value = haPaired ? "********" : "";
    }
    if (haEnCb && document.activeElement !== haEnCb) {
      haEnCb.checked = Boolean(ha.enabled ?? cfg.ha_enabled);
    }
    haTestBtn?.classList.toggle("hidden", !haPaired);
    haRefBtn?.classList.toggle("hidden", !haPaired);
    haUnpBtn?.classList.toggle("hidden", !haPaired);
    haPickerWrap?.classList.toggle("hidden", !haPaired);

    if (haBadge) {
      if (haPaired) {
        const selCnt = haSelectedIds.length;
        haBadge.textContent = selCnt > 0
          ? tx(`Tilkoblet • ${selCnt} lys valgt`, `Connected • ${selCnt} lights selected`)
          : tx("Tilkoblet • velg lys under", "Connected • pick lights below");
        haBadge.className = selCnt > 0
          ? "rounded-full border border-emerald-400/50 bg-emerald-500/20 px-2.5 py-1 text-[11px] font-extrabold text-emerald-200"
          : "rounded-full border border-amber-400/45 bg-amber-500/15 px-2.5 py-1 text-[11px] font-extrabold text-amber-200";
      } else {
        haBadge.textContent = tx("Ikke tilkoblet", "Not connected");
        haBadge.className = "rounded-full border border-white/10 bg-white/[0.05] px-2.5 py-1 text-[11px] font-bold text-zinc-400";
      }
    }

    if (haGrid && haPaired) {
      const lightsList = Array.isArray(ha.lights) ? ha.lights : [];
      const gridSig = `${haSelectedIds.join(",")}|${lightsList.map((l) => `${l.entity_id}:${l.name}:${l.cap}:${l.state}`).join("|")}`;
      if (haGrid.dataset.sig !== gridSig) {
        haGrid.dataset.sig = gridSig;
        haGrid.replaceChildren();
        if (!lightsList.length) {
          const emptyP = document.createElement("p");
          emptyP.className = "col-span-full text-xs text-zinc-300";
          emptyP.textContent = tx(
            "Fant ingen lys (light.*) i Home Assistant ennå. Legg til lamper i Home Assistant og klikk «↻ Oppdater lys».",
            "No lights (light.*) found in Home Assistant yet. Add lights in Home Assistant and click '↻ Refresh lights'."
          );
          haGrid.appendChild(emptyP);
        } else {
          lightsList.forEach((l) => {
            const selected = haSelectedIds.includes(l.entity_id);
            const btn = document.createElement("button");
            btn.type = "button";
            btn.setAttribute("aria-pressed", selected ? "true" : "false");
            btn.className = selected
              ? "flex items-center justify-between gap-2 rounded-xl border-2 border-amber-400 bg-amber-500/20 px-3 py-2.5 text-left transition"
              : "flex items-center justify-between gap-2 rounded-xl border border-white/10 bg-zinc-900/90 px-3 py-2.5 text-left transition hover:border-white/30";

            const left = document.createElement("div");
            left.className = "min-w-0";
            const title = document.createElement("p");
            title.className = "truncate text-xs font-extrabold text-white";
            const icon = l.is_group ? "🏠 " : (l.cap === "rgb" ? "🎨 " : "💡 ");
            title.textContent = `${icon}${l.name || l.entity_id}`;
            left.appendChild(title);

            const capSub = document.createElement("p");
            capSub.className = "mt-0.5 truncate text-[10.5px] text-zinc-300";
            const capLabel = l.cap === "rgb"
              ? tx("Full farge", "Full color")
              : l.cap === "ct"
                ? tx("Varm/kald hvit", "Color temp")
                : l.cap === "bri"
                  ? tx("Dimbar", "Dimmable")
                  : tx("Av/På", "On/Off");
            capSub.textContent = `${capLabel} • ${l.entity_id}`;
            left.appendChild(capSub);
            btn.appendChild(left);

            const check = document.createElement("span");
            check.className = selected
              ? "inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-amber-400 text-xs font-black text-zinc-950"
              : "inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-full border border-white/20 text-xs text-transparent";
            check.textContent = "✓";
            btn.appendChild(check);

            btn.addEventListener("click", async () => {
              const curIds = Array.isArray(latestAtmosphereState?.ha?.entity_ids)
                ? [...latestAtmosphereState.ha.entity_ids]
                : [];
              const nextIds = curIds.includes(l.entity_id)
                ? curIds.filter((x) => x !== l.entity_id)
                : [...curIds, l.entity_id];
              try {
                const res = await apiRequest("/api/admin/atmosphere/ha/select", "POST", {
                  ha_entity_ids: nextIds,
                  ha_enabled: nextIds.length > 0,
                });
                if (res.atmosphere) renderAtmosphereView(res.atmosphere);
              } catch (err) {
                showToast(err.message, true);
              }
            });

            haGrid.appendChild(btn);
          });
        }
      }
    }

    const hueGrpSel = document.getElementById("atm-hue-group-select");
    if (hueGrpSel && document.activeElement !== hueGrpSel) {
      const grps = Array.isArray(hue.groups) && hue.groups.length
        ? hue.groups
        : [{ id: String(hue.group_id || cfg.hue_group_id || "0"), name: hue.group_name || cfg.hue_group_name || tx("Alle Hue-lys", "All Hue lights"), lights_count: 0 }];
      const curGid = String(hue.group_id || cfg.hue_group_id || "0");
      const sig = `${curGid}|${grps.map((g) => `${g.id}:${g.name}:${g.lights_count || 0}`).join(",")}`;
      if (hueGrpSel.dataset.sig !== sig) {
        hueGrpSel.dataset.sig = sig;
        clearChildren(hueGrpSel);
        grps.forEach((g) => {
          const opt = document.createElement("option");
          opt.value = String(g.id);
          const cnt = Number(g.lights_count || 0);
          opt.textContent = cnt > 0 ? `${g.name} (${cnt} ${tx("lys", "lights")})` : g.name;
          if (String(g.id) === curGid) opt.selected = true;
          hueGrpSel.appendChild(opt);
        });
      }
    }

    const fsCv = document.getElementById("fs-atmosphere-canvas");
    if (fsCv && fsCv.getContext) {
      const ctx = fsCv.getContext("2d");
      const w = fsCv.width;
      const h = fsCv.height;
      const bass = Number(atm.bass_energy || 0);
      const rBoost = Math.round(w * (0.52 + bass * 0.22));
      ctx.clearRect(0, 0, w, h);
      const g1 = ctx.createRadialGradient(w * 0.25, h * 0.28, 8, w * 0.25, h * 0.28, rBoost);
      g1.addColorStop(0, pal[0]);
      g1.addColorStop(1, "rgba(0,0,0,0)");
      ctx.fillStyle = g1;
      ctx.fillRect(0, 0, w, h);

      const g2 = ctx.createRadialGradient(w * 0.78, h * 0.72, 8, w * 0.78, h * 0.72, rBoost);
      g2.addColorStop(0, pal[2]);
      g2.addColorStop(1, "rgba(0,0,0,0)");
      ctx.fillStyle = g2;
      ctx.fillRect(0, 0, w, h);
    }
  }

  let latestFollowMeState = null;

  function renderFollowMeView(fm) {
    if (!fm || typeof fm !== "object") return;
    latestFollowMeState = fm;
    const cfg = fm.config || {};
    const enCb = document.getElementById("fm-enable-cb");
    const modeSel = document.getElementById("fm-mode-select");
    const stTxt = document.getElementById("fm-tracked-status");
    const clrBtn = document.getElementById("fm-clear-btn");
    const hasTracked = Boolean(cfg.tracked_mac);
    if (enCb && document.activeElement !== enCb) enCb.checked = Boolean(fm.enabled && hasTracked);
    if (modeSel && document.activeElement !== modeSel && cfg.mode) modeSel.value = cfg.mode;
    if (clrBtn) clrBtn.classList.toggle("hidden", !hasTracked);

    if (stTxt) {
      if (!hasTracked) {
        stTxt.textContent = tx(
          "Trykk «Skann nærhet» for å velge klokke, telefon eller brikke",
          "Tap 'Scan nearby' to pick your watch, phone, or tag"
        );
      } else {
        const locRssi = fm.local_rssi_dbm != null ? `${fm.local_rssi_dbm} dBm` : "—";
        const peerParts = (fm.peers || [])
          .filter((p) => p && p.rssi_dbm != null)
          .map((p) => `${p.name}: ${p.rssi_dbm} dBm`);
        const ownerTag = fm.active_owner_id && fm.active_owner_id !== "self"
          ? ` • 📍 ${fm.active_owner_id}`
          : "";
        stTxt.textContent = `✓ ${cfg.tracked_label || cfg.tracked_mac} • ${tx("Her", "Here")}: ${locRssi}${peerParts.length ? " | " + peerParts.join(" | ") : ""}${ownerTag}`;
      }
    }

    const list = document.getElementById("fm-discovered-list");
    if (list) {
      if (!Array.isArray(fm.discovered) || fm.discovered.length === 0) {
        if (list.dataset.sig !== "empty") {
          list.dataset.sig = "empty";
          clearChildren(list);
        }
        return;
      }
      const sig = `${cfg.tracked_mac}:${fm.discovered.map((d) => `${d.mac}:${d.rssi_dbm}`).join("|")}`;
      if (list.dataset.sig !== sig) {
        list.dataset.sig = sig;
        clearChildren(list);
        fm.discovered.slice(0, 6).forEach((dev) => {
          const isPicked = cfg.tracked_mac && cfg.tracked_mac.toUpperCase() === String(dev.mac || "").toUpperCase();
          const rssiNum = Number(dev.rssi_dbm ?? -95);
          const bars = rssiNum >= -55 ? "▂▄▆█" : rssiNum >= -68 ? "▂▄▆_" : rssiNum >= -80 ? "▂▄__" : "▂___";
          const btn = el(
            "button",
            isPicked
              ? "flex w-full items-center justify-between rounded-xl border border-sky-400/55 bg-sky-500/20 px-2.5 py-1.5 text-left text-[11px] font-extrabold text-white"
              : "flex w-full items-center justify-between rounded-xl border border-white/10 bg-black/30 px-2.5 py-1.5 text-left text-[11px] font-semibold text-zinc-200 hover:bg-white/10"
          );
          btn.type = "button";
          btn.appendChild(el("span", "truncate", `${isPicked ? "✓ " : ""}${dev.name || dev.mac}`));
          btn.appendChild(el("span", "ml-2 shrink-0 font-mono text-[10px] text-sky-300", `${bars} ${rssiNum} dBm`));
          btn.addEventListener("click", async () => {
            try {
              const res = await apiRequest("/api/player/follow-me/config", "POST", {
                tracked_mac: dev.mac,
                tracked_label: dev.name || dev.mac,
                enabled: true,
              });
              if (res.follow_me) renderFollowMeView(res.follow_me);
              showToast(`${tx("Følger nå", "Now following")}: ${dev.name || dev.mac}`);
            } catch (err) {
              showToast(err.message, true);
            }
          });
          list.appendChild(btn);
        });
      }
    }
  }

  function applySpatialAmbientGlowColors(r1, g1, b1, r2, g2, b2) {
    const root = document.documentElement;
    if (!root) return;
    const clampGlow = (v, lo = 26, hi = 212) => Math.max(lo, Math.min(hi, Math.round(Number(v) || 0)));
    root.style.setProperty("--glow-r1", String(clampGlow(r1)));
    root.style.setProperty("--glow-g1", String(clampGlow(g1)));
    root.style.setProperty("--glow-b1", String(clampGlow(b1)));
    root.style.setProperty("--glow-r2", String(clampGlow(r2)));
    root.style.setProperty("--glow-g2", String(clampGlow(g2)));
    root.style.setProperty("--glow-b2", String(clampGlow(b2)));
  }

  function hexToRgbTuple(hex) {
    const m = /^#?([0-9a-f]{6})$/i.exec(String(hex || "").trim());
    if (!m) return null;
    const n = parseInt(m[1], 16);
    return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
  }

  function extractArtworkGlowFromImg(imgEl, fallbackHex) {
    try {
      if (imgEl && imgEl.complete && imgEl.naturalWidth > 0 && !imgEl.classList.contains("hidden")) {
        const cv = document.createElement("canvas");
        cv.width = 16;
        cv.height = 16;
        const ctx = cv.getContext("2d", { willReadFrequently: true });
        if (ctx) {
          ctx.drawImage(imgEl, 0, 0, 16, 16);
          const data = ctx.getImageData(0, 0, 16, 16).data;
          let best1 = null;
          let bestScore1 = -1;
          let sumR = 0;
          let sumG = 0;
          let sumB = 0;
          let count = 0;
          for (let i = 0; i < data.length; i += 4) {
            const a = data[i + 3];
            if (a < 140) continue;
            const r = data[i];
            const g = data[i + 1];
            const b = data[i + 2];
            const maxC = Math.max(r, g, b);
            const minC = Math.min(r, g, b);
            const lum = 0.299 * r + 0.587 * g + 0.114 * b;
            if (lum < 22 || lum > 240) continue;
            const sat = maxC === 0 ? 0 : (maxC - minC) / maxC;
            const score = sat * 1.45 + (1 - Math.abs(lum - 128) / 128) * 0.45;
            if (score > bestScore1) {
              bestScore1 = score;
              best1 = [r, g, b];
            }
            sumR += r;
            sumG += g;
            sumB += b;
            count += 1;
          }
          if (best1 && count > 0) {
            const avg = [sumR / count, sumG / count, sumB / count];
            applySpatialAmbientGlowColors(best1[0], best1[1], best1[2], avg[0], avg[1], avg[2]);
            return;
          }
        }
      }
    } catch (_err) {
      // Samme-opprinnelse / SVG fallback håndteres under
    }
    const rgb = hexToRgbTuple(fallbackHex);
    if (rgb) {
      applySpatialAmbientGlowColors(rgb[0], rgb[1], rgb[2], rgb[0] * 0.72 + 45, rgb[1] * 0.65 + 28, rgb[2] * 0.55 + 20);
    } else {
      applySpatialAmbientGlowColors(162, 42, 38, 204, 112, 36);
    }
  }

  function updateSpatialListenView(status, mediaArtUrl) {
    if (!status) return;
    const playing = Boolean(status.playing);
    const src = String(status.source || "idle");

    // Aktiv kilde-utheving på de 4 Spatial Glass-kortene på «Lytt nå»
    document.getElementById("spatial-card-cd")?.classList.toggle("is-active-source", playing && src === "cd");
    document.getElementById("spatial-card-vinyl")?.classList.toggle("is-active-source", (playing && src === "line_in") || Boolean(status.vinyl_studio?.active));
    document.getElementById("spatial-card-dab")?.classList.toggle("is-active-source", playing && (src === "dab_fm" || src === "dab" || src === "fm" || src === "rtlsdr"));
    document.getElementById("spatial-card-flac")?.classList.toggle("is-active-source", playing && (src === "library" || src === "nas"));

    // Vinyl / Line-In & Vinyl-Studio status på Spatial-kortet
    const vinylSub = document.getElementById("spatial-vinyl-sub");
    const vinylPlayBtn = document.getElementById("spatial-vinyl-play-btn");
    if (vinylSub) {
      if (status.vinyl_studio?.active) {
        vinylSub.textContent = tx("⏺ Tar opp LP til FLAC...", "⏺ Recording LP to FLAC...");
      } else if (playing && src === "line_in") {
        const vidTitle = status.vinyl_id?.last_match?.title;
        vinylSub.textContent = vidTitle ? `Spiller • ${vidTitle}` : tx("Spiller nå • Line-In aktiv", "Playing • Line-In active");
      } else if (status.line_in?.available) {
        vinylSub.textContent = tx("Klar • Lytt eller rip til FLAC", "Ready • Listen or rip to FLAC");
      } else {
        vinylSub.textContent = tx("Vinyl-Studio • FLAC & Vinyl-ID", "Vinyl Studio • FLAC & Vinyl-ID");
      }
    }
    if (vinylPlayBtn) {
      const showVinylBtn = Boolean(status.line_in?.available);
      vinylPlayBtn.classList.toggle("hidden", !showVinylBtn);
      vinylPlayBtn.classList.toggle("flex", showVinylBtn);
    }

    // DAB+ / FM status på Spatial-kortet
    const dabSub = document.getElementById("spatial-dab-sub");
    if (dabSub && status.rtlsdr) {
      if (status.rtlsdr.playing && status.rtlsdr.label) {
        dabSub.textContent = status.rtlsdr.label;
      } else if (status.rtlsdr.dongle_present) {
        dabSub.textContent = tx("RTL-SDR klar • DAB+ & FM", "RTL-SDR ready • DAB+ & FM");
      }
    }

    // Forrige/Neste knapper i Dynamic Island: synlige på lg+ når CD eller spolbar kilde spiller
    const canStepOrSeek = Boolean(
      playing && (src === "cd" || src === "podcast" || src === "audiobook" || src === "library" || src === "nas" || Number(status.media_duration_sec) > 0)
    );
    const prevBtn = document.getElementById("pill-prev-btn");
    const nextBtn = document.getElementById("pill-next-btn");
    if (prevBtn) {
      prevBtn.classList.toggle("lg:inline-flex", canStepOrSeek);
    }
    if (nextBtn) {
      nextBtn.classList.toggle("lg:inline-flex", canStepOrSeek);
    }

    // Dynamisk Ambient Cover-glød når kunstverk eller kanal endres
    const fallbackHex = status.station?.accent_color || "";
    const glowKey = `${playing ? "1" : "0"}|${src}|${mediaArtUrl || ""}|${fallbackHex}`;
    if (glowKey !== lastGlowArtKey) {
      lastGlowArtKey = glowKey;
      if (!playing) {
        applySpatialAmbientGlowColors(162, 42, 38, 204, 112, 36);
      } else {
        const npImg = document.getElementById("now-playing-img");
        if (npImg && !npImg.complete) {
          npImg.addEventListener("load", () => extractArtworkGlowFromImg(npImg, fallbackHex), { once: true });
        } else {
          extractArtworkGlowFromImg(npImg, fallbackHex);
        }
      }
    }
  }

  function bindSpatialGlassControls() {
    // 1. Hurtigmeny ( Tannhjul -> Språk / Kiosk / Admin )
    const prefsBtn = document.getElementById("toggle-quick-prefs-btn");
    const prefsPop = document.getElementById("quick-prefs-popover");
    const closeQuickPrefs = () => {
      prefsPop?.classList.add("hidden");
      prefsBtn?.setAttribute("aria-expanded", "false");
    };
    prefsBtn?.addEventListener("click", (ev) => {
      ev.stopPropagation();
      if (!prefsPop) return;
      const willOpen = prefsPop.classList.contains("hidden");
      if (willOpen) closeAllPopovers();
      prefsPop.classList.toggle("hidden", !willOpen);
      prefsBtn.setAttribute("aria-expanded", willOpen ? "true" : "false");
    });
    document.getElementById("open-admin-btn")?.addEventListener("click", closeQuickPrefs);
    document.getElementById("quick-open-search-btn")?.addEventListener("click", () => {
      closeQuickPrefs();
      document.getElementById("open-global-search-btn")?.click();
    });
    document.getElementById("quick-open-intercom-btn")?.addEventListener("click", () => {
      closeQuickPrefs();
      document.getElementById("open-intercom-modal-btn")?.click();
    });
    document.getElementById("quick-open-history-btn")?.addEventListener("click", () => {
      closeQuickPrefs();
      document.getElementById("open-history-modal-btn")?.click();
    });
    document.getElementById("quick-open-mood-btn")?.addEventListener("click", (ev) => {
      ev.stopPropagation();
      closeQuickPrefs();
      document.getElementById("toggle-mood-popover-btn")?.click();
    });
    document.getElementById("quick-open-fleet-btn")?.addEventListener("click", (ev) => {
      ev.stopPropagation();
      closeQuickPrefs();
      togglePopover("fleet-popover");
    });
    document.getElementById("popover-backdrop")?.addEventListener("click", () => {
      closeQuickPrefs();
      closeAllPopovers();
    });
    prefsPop?.querySelectorAll("[data-set-lang]").forEach((b) => b.addEventListener("click", closeQuickPrefs));
    document.addEventListener("click", (ev) => {
      if (prefsPop && !prefsPop.classList.contains("hidden")) {
        if (!prefsPop.contains(ev.target) && !prefsBtn?.contains(ev.target)) {
          closeQuickPrefs();
        }
      }
    });

    // 2. Snarveier fra «Lytt nå» («Se alle ->» og Podkast-fliser)
    document.querySelectorAll("[data-jump-view]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = btn.getAttribute("data-jump-view");
        if (target) switchMainView(target);
      });
    });
    document.querySelectorAll("[data-spatial-podcast-id]").forEach((tile) => {
      tile.addEventListener("click", () => {
        const fid = Number(tile.getAttribute("data-spatial-podcast-id") || 0);
        switchMainView("podcasts");
        if (fid > 0) openPodcastFeed(fid);
      });
    });

    // 3. De 4 Spatial Glass Kilde-kortene på «Lytt nå»
    const cdCard = document.getElementById("spatial-card-cd");
    const cdPlayBtn = document.getElementById("spatial-cd-play-btn");
    cdPlayBtn?.addEventListener("click", async (ev) => {
      ev.stopPropagation();
      if (cdPlayBtn.dataset.discKind === "dvd" || (!lastUsbCdStateCache?.disc_present && movieState.dvd?.disc_present)) {
        const mainT = Number(movieState.dvd?.disc?.main_title_num || 1);
        playMovieOrDvdOnTv({ kind: "dvd", dvdTitle: mainT });
        return;
      }
      const useResume = cdPlayBtn.dataset.hasResume === "1";
      try {
        const payload = useResume ? { resume: true } : { track_num: 1 };
        const res = await apiRequest("/api/player/cd/play", "POST", payload);
        if (res.usb_cd) renderUsbCdView(res.usb_cd);
        if (res.status) renderStatus(res.status);
        showToast(useResume ? tx("Fortsetter CD der du slapp!", "Resuming CD where you left off!") : tx("Starter lyd-CD...", "Starting audio CD..."));
      } catch (err) {
        showToast(err.message, true);
      }
    });
    const openCdPane = () => {
      if (!lastUsbCdStateCache?.disc_present && (movieState.dvd?.disc_present || movieState.dvd?.probing)) {
        switchMainView("tv");
        switchTvSubtab("movies");
        return;
      }
      switchMainView("library");
      switchLibrarySubtab("cd");
    };
    cdCard?.addEventListener("click", openCdPane);
    cdCard?.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" || ev.key === " ") {
        ev.preventDefault();
        openCdPane();
      }
    });

    const vinylCard = document.getElementById("spatial-card-vinyl");
    const vinylPlayBtn = document.getElementById("spatial-vinyl-play-btn");
    const openVinylPane = () => {
      switchMainView("library");
      switchLibrarySubtab("vinyl");
    };
    vinylPlayBtn?.addEventListener("click", (ev) => {
      ev.stopPropagation();
      if (lastKnownStatus?.line_in?.available) {
        startLineInNow();
      } else {
        openVinylPane();
      }
    });
    vinylCard?.addEventListener("click", openVinylPane);
    vinylCard?.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" || ev.key === " ") {
        ev.preventDefault();
        openVinylPane();
      }
    });

    document.getElementById("spatial-card-dab")?.addEventListener("click", () => {
      switchMainView("library");
      switchLibrarySubtab("dab");
    });
    document.getElementById("spatial-dab-play-btn")?.addEventListener("click", (ev) => {
      ev.stopPropagation();
      switchMainView("library");
      switchLibrarySubtab("dab");
    });
    document.getElementById("spatial-card-flac")?.addEventListener("click", () => {
      switchMainView("library");
      switchLibrarySubtab("local");
    });
    document.getElementById("spatial-flac-play-btn")?.addEventListener("click", (ev) => {
      ev.stopPropagation();
      switchMainView("library");
      switchLibrarySubtab("local");
    });
    document.getElementById("spatial-card-radio")?.addEventListener("click", () => {
      switchMainView("radio");
    });
    document.getElementById("spatial-radio-play-btn")?.addEventListener("click", (ev) => {
      ev.stopPropagation();
      togglePlayOrFirstFavorite();
    });
    document.getElementById("spatial-card-audiobooks")?.addEventListener("click", () => {
      switchMainView("audiobooks");
    });
    document.getElementById("spatial-ab-play-btn")?.addEventListener("click", (ev) => {
      ev.stopPropagation();
      const resumeBtn = document.getElementById("listen-ab-resume-btn");
      const abCard = document.getElementById("listen-continue-audiobook");
      if (resumeBtn && abCard && !abCard.classList.contains("hidden")) {
        resumeBtn.click();
      } else {
        switchMainView("audiobooks");
      }
    });

    // 4. Forrige / Neste på flytende spillerpille (CD-spor, lokalt biblioteksutvalg eller -15s / +30s spoling)
    const stepOrSeekFromPill = async (dir) => {
      const st = lastKnownStatus;
      if (st?.source === "cd" && lastUsbCdStateCache?.disc) {
        const cur = Number(lastUsbCdStateCache.current_track || 1);
        const total = Math.max(1, Number(lastUsbCdStateCache.disc.track_count || 1));
        const nextTrack = Math.max(1, Math.min(total, cur + dir));
        try {
          const res = await apiRequest("/api/player/cd/play", "POST", { track_num: nextTrack });
          if (res.usb_cd) renderUsbCdView(res.usb_cd);
          if (res.status) renderStatus(res.status);
        } catch (err) {
          showToast(err.message, true);
        }
        return;
      }
      if (st?.source === "library" && localLibraryPlayQueue.length > 1 && localLibraryPlayIndex >= 0) {
        const nextIdx = Math.max(0, Math.min(localLibraryPlayQueue.length - 1, localLibraryPlayIndex + dir));
        if (nextIdx !== localLibraryPlayIndex) {
          await playLocalLibraryTrackAt(localLibraryPlayQueue, nextIdx);
          return;
        }
      }
      seekMedia(dir < 0 ? -15 : 30);
    };

    // 4B. Flerfil- og Mappeopplasting til Lokalt Musikkbibliotek (Velg filer + Velg mappe + Drag & Drop)
    const filesInp = document.getElementById("lib-upload-files-input");
    const folderInp = document.getElementById("lib-upload-folder-input");
    const dropzone = document.getElementById("lib-upload-dropzone");
    const cancelUpBtn = document.getElementById("lib-upload-cancel-btn");

    filesInp?.addEventListener("change", () => {
      const picked = Array.from(filesInp.files || []).map((f) => ({
        file: f,
        relPath: f.webkitRelativePath || f.name,
      }));
      filesInp.value = "";
      if (picked.length) enqueueLibraryUploads(picked);
    });

    folderInp?.addEventListener("change", () => {
      const picked = Array.from(folderInp.files || []).map((f) => ({
        file: f,
        relPath: f.webkitRelativePath || f.name,
      }));
      folderInp.value = "";
      if (picked.length) enqueueLibraryUploads(picked);
    });

    cancelUpBtn?.addEventListener("click", () => {
      libUploadState.abortRequested = true;
      if (libUploadState.activeAbortCtrl) {
        try {
          libUploadState.activeAbortCtrl.abort();
        } catch (_e) {}
      }
    });

    if (dropzone) {
      let dragDepth = 0;
      const setDropHighlight = (on) => {
        dropzone.classList.toggle("border-amber-400/70", on);
        dropzone.classList.toggle("bg-amber-500/10", on);
        dropzone.classList.toggle("border-white/15", !on);
      };
      dropzone.addEventListener("dragenter", (ev) => {
        ev.preventDefault();
        dragDepth += 1;
        setDropHighlight(true);
      });
      dropzone.addEventListener("dragover", (ev) => {
        ev.preventDefault();
        if (ev.dataTransfer) ev.dataTransfer.dropEffect = "copy";
      });
      dropzone.addEventListener("dragleave", (ev) => {
        ev.preventDefault();
        dragDepth = Math.max(0, dragDepth - 1);
        if (dragDepth === 0) setDropHighlight(false);
      });
      dropzone.addEventListener("drop", async (ev) => {
        ev.preventDefault();
        dragDepth = 0;
        setDropHighlight(false);
        const collected = await collectDroppedEntries(ev.dataTransfer);
        if (collected.length) {
          enqueueLibraryUploads(collected);
        } else {
          showToast(tx("Fant ingen musikkfiler i det du slapp.", "No music files found in dropped items."), true);
        }
      });
    }
    document.getElementById("pill-prev-btn")?.addEventListener("click", () => stepOrSeekFromPill(-1));
    document.getElementById("pill-next-btn")?.addEventListener("click", () => stepOrSeekFromPill(1));

    // 5. Globalt Spotlight-søk (🔍 i topplinjen + Cmd/Ctrl+K)
    const searchModal = document.getElementById("global-search-modal");
    const searchInput = document.getElementById("global-search-input");
    const searchResults = document.getElementById("global-search-results");
    let cachedHistoryForSearch = [];

    const closeGlobalSearch = () => {
      searchModal?.classList.add("hidden");
      searchModal?.classList.remove("flex");
    };
    const renderGlobalSearchHits = (rawQ) => {
      if (!searchResults) return;
      clearChildren(searchResults);
      const q = String(rawQ || "").trim().toLowerCase();

      const hits = [];
      const seenSlugs = new Set();
      document.querySelectorAll("[data-station-card][data-slug]").forEach((card) => {
        const slug = card.getAttribute("data-slug") || "";
        if (!slug || seenSlugs.has(slug)) return;
        const name = (card.getAttribute("data-station-name") || card.textContent || "").trim();
        const hay = `${name} ${slug}`.toLowerCase();
        if (!q || hay.includes(q)) {
          seenSlugs.add(slug);
          hits.push({
            badge: "RADIO",
            badgeCls: "bg-amber-500/20 text-amber-200 border-amber-400/30",
            title: card.getAttribute("data-station-name") || slug,
            sub: card.getAttribute("data-category")?.toUpperCase() || "Direkteradio",
            onPick: () => {
              closeGlobalSearch();
              playStation(slug);
            },
          });
        }
      });

      document.querySelectorAll("[data-spatial-podcast-id]").forEach((tile) => {
        const fid = Number(tile.getAttribute("data-spatial-podcast-id") || 0);
        const title = (tile.querySelector("p")?.textContent || "").trim();
        if (fid > 0 && title && (!q || title.toLowerCase().includes(q))) {
          hits.push({
            badge: "PODKAST",
            badgeCls: "bg-purple-500/20 text-purple-200 border-purple-400/30",
            title,
            sub: tx("Åpne episodeliste", "Open episodes"),
            onPick: () => {
              closeGlobalSearch();
              switchMainView("podcasts");
              openPodcastFeed(fid);
            },
          });
        }
      });

      cachedAudiobooksForSearch.forEach((ab) => {
        const hay = `${ab.title || ""} ${ab.author || ""} ${ab.narrator || ""} ${ab.description || ""}`.toLowerCase();
        if (!q || hay.includes(q)) {
          hits.push({
            badge: tx("LYDBOK", "AUDIOBOOK"),
            badgeCls: "bg-amber-500/20 text-amber-200 border-amber-400/35",
            title: ab.title || "Lydbok",
            sub: [ab.author, ab.narrator ? `${tx("Lest av", "Read by")} ${ab.narrator}` : ""].filter(Boolean).join(" • "),
            onPick: () => {
              closeGlobalSearch();
              switchMainView("audiobooks");
              openAudiobookDetailModal(ab.book_uid);
            },
          });
        }
      });

      if (lastUsbCdStateCache?.disc?.tracks) {
        const d = lastUsbCdStateCache.disc;
        d.tracks.forEach((tr) => {
          const tTitle = tr.title || `Spor ${tr.number}`;
          const hay = `${tTitle} ${d.artist || ""} ${d.album || ""}`.toLowerCase();
          if (q && hay.includes(q)) {
            hits.push({
              badge: "CD",
              badgeCls: "bg-sky-500/20 text-sky-200 border-sky-400/30",
              title: `${tr.number}. ${tTitle}`,
              sub: `${d.artist || "Lyd-CD"} – ${d.album || ""}`,
              onPick: async () => {
                closeGlobalSearch();
                const res = await apiRequest("/api/player/cd/play", "POST", { track_num: tr.number }).catch(() => null);
                if (res?.usb_cd) renderUsbCdView(res.usb_cd);
                if (res?.status) renderStatus(res.status);
              },
            });
          }
        });
      }

      cachedHistoryForSearch.forEach((it) => {
        const subMeta = [it.station_name || it.station_or_album, it.album, it.time_str].filter(Boolean).join(" · ");
        const hay = `${it.title || ""} ${it.artist || ""} ${it.album || ""} ${it.station_name || ""} ${it.station_or_album || ""}`.toLowerCase();
        if (q && hay.includes(q)) {
          hits.push({
            badge: "HISTORIKK",
            badgeCls: "bg-emerald-500/20 text-emerald-200 border-emerald-400/30",
            title: `${it.artist ? it.artist + " – " : ""}${it.title || ""}`,
            sub: subMeta || it.source || "",
            onPick: () => {
              closeGlobalSearch();
              document.getElementById("open-history-modal-btn")?.click();
            },
          });
        }
      });

      const capped = hits.slice(0, q ? 24 : 10);
      if (!capped.length) {
        searchResults.appendChild(
          el("p", "py-6 text-center text-xs text-zinc-400", tx("Ingen treff – prøv et annet søkeord.", "No matches – try another search term."))
        );
        return;
      }

      capped.forEach((h) => {
        const btn = el(
          "button",
          "flex w-full items-center justify-between gap-3 rounded-2xl border border-white/[0.06] bg-white/[0.03] px-3.5 py-2.5 text-left transition hover:bg-white/[0.09]"
        );
        btn.type = "button";
        const left = el("div", "min-w-0 flex-1");
        left.appendChild(el("p", "truncate text-xs font-extrabold text-white sm:text-sm", h.title));
        if (h.sub) left.appendChild(el("p", "truncate text-[11px] text-zinc-400", h.sub));
        const badge = el("span", `shrink-0 rounded-full border px-2.5 py-0.5 font-mono text-[10px] font-extrabold ${h.badgeCls}`, h.badge);
        btn.appendChild(left);
        btn.appendChild(badge);
        btn.addEventListener("click", h.onPick);
        searchResults.appendChild(btn);
      });
    };

    const openGlobalSearch = async () => {
      closeQuickPrefs();
      if (!searchModal) return;
      searchModal.classList.remove("hidden");
      searchModal.classList.add("flex");
      if (searchInput) {
        searchInput.value = "";
        renderGlobalSearchHits("");
        setTimeout(() => searchInput.focus(), 30);
      }
      const histRes = await apiRequest("/api/player/history").catch(() => null);
      const histItems = histRes?.history || histRes?.items;
      if (Array.isArray(histItems)) {
        cachedHistoryForSearch = histItems;
        if (searchInput?.value) renderGlobalSearchHits(searchInput.value);
      }
    };

    document.getElementById("open-global-search-btn")?.addEventListener("click", openGlobalSearch);
    document.getElementById("global-search-close-btn")?.addEventListener("click", closeGlobalSearch);
    searchModal?.addEventListener("click", (ev) => {
      if (ev.target === searchModal) closeGlobalSearch();
    });
    searchInput?.addEventListener("input", () => renderGlobalSearchHits(searchInput.value));

    // 6. Temavelger-galleri (alle 5 Midio UX-konsepter: Nordic, Spatial, Hi-Fi Rack, Roon, Familie Bento)
    const themeModal = document.getElementById("theme-picker-modal");
    const openThemeModal = () => {
      closeQuickPrefs();
      if (!themeModal) return;
      syncThemePickerBadges(document.documentElement.dataset.theme || "spatial");
      themeModal.classList.remove("hidden");
      themeModal.classList.add("flex");
    };
    const closeThemeModal = () => {
      themeModal?.classList.add("hidden");
      themeModal?.classList.remove("flex");
    };
    document.getElementById("open-theme-modal-btn")?.addEventListener("click", openThemeModal);
    document.getElementById("quick-open-theme-btn")?.addEventListener("click", openThemeModal);
    document.getElementById("close-theme-modal-btn")?.addEventListener("click", closeThemeModal);
    themeModal?.addEventListener("click", (ev) => {
      if (ev.target === themeModal) closeThemeModal();
    });
    document.querySelectorAll("[data-pick-theme]").forEach((cardBtn) => {
      cardBtn.addEventListener("click", () => {
        const picked = cardBtn.getAttribute("data-pick-theme") || "spatial";
        applyUiTheme(picked, true);
        closeThemeModal();
        const meta = UI_THEMES_META[picked] || UI_THEMES_META.spatial;
        showToast(tx(`Tema endret til «${meta.name}»`, `Theme changed to "${meta.name}"`));
      });
    });

    // 7. Felles og temaspesifikke kontroller for Nordic, Hi-Fi Studio Rack, Roon Editorial og Familie Bento-Hub
    const handleThemeSourcePick = async (srcKey) => {
      if (srcKey === "cd") {
        if (lastUsbCdStateCache?.disc_present && (!lastKnownStatus?.playing || lastKnownStatus.source !== "cd")) {
          const hasRes = lastUsbCdStateCache.resume && Number(lastUsbCdStateCache.resume.track_num) >= 1;
          try {
            const res = await apiRequest("/api/player/cd/play", "POST", hasRes ? { resume: true } : { track_num: 1 });
            if (res.usb_cd) renderUsbCdView(res.usb_cd);
            if (res.status) renderStatus(res.status);
            showToast(tx("Starter lyd-CD...", "Starting audio CD..."));
          } catch (err) {
            showToast(err.message, true);
          }
        } else {
          switchMainView("library");
          switchLibrarySubtab("cd");
        }
      } else if (srcKey === "vinyl") {
        switchMainView("library");
        switchLibrarySubtab("vinyl");
      } else if (srcKey === "local") {
        switchMainView("library");
        switchLibrarySubtab("local");
      } else if (srcKey === "dab") {
        switchMainView("library");
        switchLibrarySubtab("dab");
      } else if (srcKey === "podcast" || srcKey === "podcasts") {
        switchMainView("podcasts");
      } else if (srcKey === "tv") {
        switchMainView("tv");
      } else if (srcKey === "radio") {
        if (!lastKnownStatus?.playing || lastKnownStatus.source !== "radio") {
          togglePlayOrFirstFavorite();
        } else {
          switchMainView("radio");
        }
      }
    };

    document.querySelectorAll("[data-theme-open-rooms]").forEach((btn) => {
      btn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        togglePopover("speakers-popover");
      });
    });
    document.querySelectorAll("[data-theme-source]").forEach((btn) => {
      btn.addEventListener("click", () => {
        handleThemeSourcePick(btn.getAttribute("data-theme-source") || "local");
      });
    });

    // Tema 1: Nordic Editorial (inkl. venstreskinne-innstillinger og toppknapper)
    document.getElementById("nordic-play-btn")?.addEventListener("click", togglePlayOrFirstFavorite);
    document.getElementById("nordic-seek-back-btn")?.addEventListener("click", () => seekMedia(-15));
    document.getElementById("nordic-prev-btn")?.addEventListener("click", () => stepOrSeekFromPill(-1));
    document.getElementById("nordic-next-btn")?.addEventListener("click", () => stepOrSeekFromPill(1));
    document.getElementById("nordic-fs-btn")?.addEventListener("click", () => {
      document.getElementById("open-fullscreen-player-btn")?.click();
    });
    document.getElementById("nordic-top-intercom-btn")?.addEventListener("click", () => {
      document.getElementById("open-intercom-modal-btn")?.click();
    });
    document.getElementById("nordic-top-history-btn")?.addEventListener("click", () => {
      document.getElementById("open-history-modal-btn")?.click();
    });
    document.getElementById("nordic-rail-settings-btn")?.addEventListener("click", () => {
      document.getElementById("open-admin-btn")?.click();
    });

    // Tema 2 (Standard): Spatial Glass Flytende Mini-spiller + valgfri cockpit
    document.getElementById("spatial-mini-open-fs")?.addEventListener("click", () => {
      document.getElementById("open-fullscreen-player-btn")?.click();
    });
    document.getElementById("spatial-mini-rooms-btn")?.addEventListener("click", (ev) => {
      ev.stopPropagation();
      togglePopover("speakers-popover");
    });
    document.getElementById("spatial-mini-play-btn")?.addEventListener("click", togglePlayOrFirstFavorite);
    document.getElementById("spatial-mini-next-btn")?.addEventListener("click", () => stepOrSeekFromPill(1));

    document.getElementById("spatial-hero-play-btn")?.addEventListener("click", togglePlayOrFirstFavorite);
    document.getElementById("spatial-hero-prev-btn")?.addEventListener("click", () => stepOrSeekFromPill(-1));
    document.getElementById("spatial-hero-next-btn")?.addEventListener("click", () => stepOrSeekFromPill(1));
    document.getElementById("spatial-hero-fs-btn")?.addEventListener("click", () => {
      document.getElementById("open-fullscreen-player-btn")?.click();
    });
    document.getElementById("spatial-hero-art-btn")?.addEventListener("click", () => {
      document.getElementById("open-fullscreen-player-btn")?.click();
    });
    document.getElementById("spatial-hero-nrk-restart")?.addEventListener("click", async () => {
      const stId = lastKnownStatus?.station?.id || null;
      try {
        const r = await apiRequest("/api/player/nrk/restart", "POST", { station_id: stId });
        if (r?.status) renderStatus(r.status);
        showToast(tx("Starter NRK-programmet fra start!", "Restarting NRK program from beginning!"));
      } catch (err) {
        showToast(err.message, true);
      }
    });
    let spatialVolTimer = null;
    const applySpatialHeroVolume = (rawVal) => {
      const v = Math.max(0, Math.min(100, Math.round(Number(rawVal))));
      const sSlider = document.getElementById("spatial-hero-vol-slider");
      const sVal = document.getElementById("spatial-hero-vol-val");
      if (sSlider) sSlider.value = String(v);
      if (sVal) sVal.textContent = `${v}%`;
      const roonVol = document.getElementById("roon-bar-vol");
      if (roonVol && document.activeElement !== roonVol) roonVol.value = String(v);
      const mainSlider = document.getElementById("volume-slider");
      if (mainSlider) mainSlider.value = String(v);
      const mainVal = document.getElementById("volume-value");
      if (mainVal) mainVal.textContent = `${v} %`;
      syncHifiRotaryKnobVisual(v, false);
      if (spatialVolTimer) clearTimeout(spatialVolTimer);
      spatialVolTimer = setTimeout(() => {
        apiRequest("/api/player/volume", "POST", { volume: v, muted: false })
          .then((res) => {
            if (res?.status) renderStatus(res.status);
          })
          .catch(() => {});
      }, 90);
    };
    document.getElementById("spatial-hero-vol-slider")?.addEventListener("input", (ev) => {
      applySpatialHeroVolume(ev.target.value);
    });
    document.getElementById("spatial-vol-down")?.addEventListener("click", () => {
      const cur = Number(document.getElementById("spatial-hero-vol-slider")?.value ?? currentVolume ?? 55);
      applySpatialHeroVolume(cur - 5);
    });
    document.getElementById("spatial-vol-up")?.addEventListener("click", () => {
      const cur = Number(document.getElementById("spatial-hero-vol-slider")?.value ?? currentVolume ?? 55);
      applySpatialHeroVolume(cur + 5);
    });
    document.getElementById("spatial-hero-mute-btn")?.addEventListener("click", () => {
      document.getElementById("btn-mute-toggle")?.click();
    });

    // Tema 3: Hi-Fi Studio Rack fysiske kildebrytere, Interaktivt Dreiehjul, Loudness & Intercom
    document.querySelectorAll("[data-hifi-src]").forEach((btn) => {
      btn.addEventListener("click", () => {
        handleThemeSourcePick(btn.getAttribute("data-hifi-src") || "radio");
      });
    });

    const rotaryKnob = document.getElementById("hifi-rotary-knob");
    if (rotaryKnob) {
      let knobDragStartY = 0;
      let knobDragStartVol = 55;
      let knobDragging = false;

      rotaryKnob.addEventListener("pointerdown", (ev) => {
        ev.preventDefault();
        knobDragging = true;
        knobDragStartY = ev.clientY;
        knobDragStartVol = Number(document.getElementById("hifi-master-slider")?.value ?? currentVolume ?? 55);
        try {
          rotaryKnob.setPointerCapture(ev.pointerId);
        } catch (_e) {}
      });
      rotaryKnob.addEventListener("pointermove", (ev) => {
        if (!knobDragging) return;
        const deltaY = knobDragStartY - ev.clientY;
        const nextVol = Math.max(0, Math.min(100, Math.round(knobDragStartVol + deltaY * 0.65)));
        applySpatialHeroVolume(nextVol);
      });
      const stopKnobDrag = () => {
        knobDragging = false;
      };
      rotaryKnob.addEventListener("pointerup", stopKnobDrag);
      rotaryKnob.addEventListener("pointercancel", stopKnobDrag);
      rotaryKnob.addEventListener(
        "wheel",
        (ev) => {
          ev.preventDefault();
          const cur = Number(document.getElementById("hifi-master-slider")?.value ?? currentVolume ?? 55);
          applySpatialHeroVolume(cur + (ev.deltaY < 0 ? 3 : -3));
        },
        { passive: false }
      );
      rotaryKnob.addEventListener("keydown", (ev) => {
        const cur = Number(document.getElementById("hifi-master-slider")?.value ?? currentVolume ?? 55);
        if (ev.key === "ArrowUp" || ev.key === "ArrowRight") {
          ev.preventDefault();
          applySpatialHeroVolume(cur + 3);
        } else if (ev.key === "ArrowDown" || ev.key === "ArrowLeft") {
          ev.preventDefault();
          applySpatialHeroVolume(cur - 3);
        }
      });
    }

    document.getElementById("hifi-master-slider")?.addEventListener("input", (ev) => {
      applySpatialHeroVolume(ev.target.value);
    });
    document.getElementById("hifi-mute-btn")?.addEventListener("click", () => {
      document.getElementById("btn-mute-toggle")?.click();
    });
    document.getElementById("hifi-loudness-btn")?.addEventListener("click", () => {
      document.getElementById("loudness-toggle-btn")?.click();
    });
    document.getElementById("hifi-dsp-btn")?.addEventListener("click", (ev) => {
      ev.stopPropagation();
      const sndPop = document.getElementById("sound-popover");
      const isOpenOnEq = sndPop && !sndPop.classList.contains("hidden") && activeSoundPopoverTab === "eq";
      if (isOpenOnEq) {
        closeAllPopovers();
      } else {
        switchSoundPopoverTab("eq");
        if (sndPop?.classList.contains("hidden")) {
          togglePopover("sound-popover");
        }
      }
    });
    document.getElementById("hifi-intercom-btn")?.addEventListener("click", () => {
      document.getElementById("open-intercom-modal-btn")?.click();
    });

    // Tema 4: Roon Editorial Magazine + Mørk Obsidianspiller nederst
    document.getElementById("roon-masthead-search-btn")?.addEventListener("click", openGlobalSearch);
    document.getElementById("roon-play-btn")?.addEventListener("click", togglePlayOrFirstFavorite);
    document.getElementById("roon-fs-btn")?.addEventListener("click", () => {
      document.getElementById("open-fullscreen-player-btn")?.click();
    });
    document.getElementById("roon-history-btn")?.addEventListener("click", () => {
      document.getElementById("open-history-modal-btn")?.click();
    });
    document.getElementById("roon-open-full-history-btn")?.addEventListener("click", () => {
      document.getElementById("open-history-modal-btn")?.click();
    });
    document.getElementById("roon-bar-open-fs")?.addEventListener("click", () => {
      document.getElementById("open-fullscreen-player-btn")?.click();
    });
    document.getElementById("roon-bar-fs-btn")?.addEventListener("click", () => {
      document.getElementById("open-fullscreen-player-btn")?.click();
    });
    document.getElementById("roon-bar-play")?.addEventListener("click", togglePlayOrFirstFavorite);
    document.getElementById("roon-bar-prev")?.addEventListener("click", () => stepOrSeekFromPill(-1));
    document.getElementById("roon-bar-next")?.addEventListener("click", () => stepOrSeekFromPill(1));
    document.getElementById("roon-bar-rooms-btn")?.addEventListener("click", (ev) => {
      ev.stopPropagation();
      togglePopover("speakers-popover");
    });
    document.getElementById("roon-bar-vol")?.addEventListener("input", (ev) => {
      applySpatialHeroVolume(ev.target.value);
    });

    // Tema 5: Familie Bento-Hub + ekstra intercom-knapp
    document.getElementById("bento-play-btn")?.addEventListener("click", togglePlayOrFirstFavorite);
    document.getElementById("bento-prev-btn")?.addEventListener("click", () => stepOrSeekFromPill(-1));
    document.getElementById("bento-next-btn")?.addEventListener("click", () => stepOrSeekFromPill(1));
    document.querySelectorAll("[data-bento-jump]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const key = btn.getAttribute("data-bento-jump") || "radio";
        if (key === "radio") switchMainView("radio");
        else handleThemeSourcePick(key);
      });
    });
    document.getElementById("bento-open-rooms-btn")?.addEventListener("click", (ev) => {
      ev.stopPropagation();
      togglePopover("speakers-popover");
    });
    document.getElementById("bento-open-intercom-btn")?.addEventListener("click", () => {
      document.getElementById("open-intercom-modal-btn")?.click();
    });
    document.getElementById("extra-open-intercom-btn")?.addEventListener("click", () => {
      document.getElementById("open-intercom-modal-btn")?.click();
    });
    document.getElementById("bento-tv-evening-btn")?.addEventListener("click", () => {
      switchMainView("tv");
      switchTvSubtab("hud");
    });
    document.querySelectorAll("[data-bento-intercom]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const preset = btn.getAttribute("data-bento-intercom") || "chime";
        const msg = btn.getAttribute("data-bento-msg") || "";
        try {
          const alsoPeers = Boolean(document.getElementById("intercom-also-peers-cb")?.checked ?? true);
          const res = await apiRequest("/api/player/intercom", "POST", {
            message: msg,
            preset,
            also_peers: alsoPeers,
          });
          showToast(`📢 ${res.message || tx("Kunngjøring sendt!", "Announcement sent!")}`);
        } catch (err) {
          showToast(err.message, true);
        }
      });
    });

    applyUiTheme(document.documentElement.dataset.theme || "spatial", false);
    updateBentoClock();
    setInterval(updateBentoClock, 1000);

    document.addEventListener("keydown", (ev) => {
      if ((ev.metaKey || ev.ctrlKey) && ev.key.toLowerCase() === "k") {
        ev.preventDefault();
        openGlobalSearch();
      } else if (ev.key === "Escape") {
        closeQuickPrefs();
        if (themeModal && !themeModal.classList.contains("hidden")) {
          closeThemeModal();
        }
        if (searchModal && !searchModal.classList.contains("hidden")) {
          closeGlobalSearch();
        }
      }
    });
  }

  const UI_THEMES_META = {
    nordic: {
      name: "Nordic Editorial",
      themeColor: "#0d0e11",
      ringCls: ["ring-2", "ring-amber-400/70", "border-amber-300/70"],
    },
    spatial: {
      name: "Spatial Glass & Cover Glow",
      themeColor: "#09080b",
      ringCls: ["ring-2", "ring-amber-400/70", "border-amber-300/70"],
    },
    hifi: {
      name: "Hi-Fi Studio Rack",
      themeColor: "#08090c",
      ringCls: ["ring-2", "ring-emerald-400/70", "border-emerald-300/70"],
    },
    roon: {
      name: "Roon Editorial Magazine",
      themeColor: "#f5f2eb",
      ringCls: ["ring-2", "ring-amber-400/70", "border-amber-300/70"],
    },
    bento: {
      name: "Familie Bento-Hub",
      themeColor: "#0a0e17",
      ringCls: ["ring-2", "ring-sky-400/70", "border-sky-300/70"],
    },
  };

  let latestBentoWidgetsCache = null;
  let lastThemeRoomsSignature = "";
  let lastLocalThemePickTs = 0;

  function syncThemePickerBadges(activeId) {
    const allRingClasses = [
      "ring-2",
      "ring-amber-400/70",
      "border-amber-300/70",
      "ring-emerald-400/70",
      "border-emerald-300/70",
      "ring-sky-400/70",
      "border-sky-300/70",
    ];
    document.querySelectorAll("[data-pick-theme]").forEach((card) => {
      const tid = card.getAttribute("data-pick-theme") || "";
      const isSelected = tid === activeId;
      card.setAttribute("aria-pressed", isSelected ? "true" : "false");
      allRingClasses.forEach((c) => card.classList.remove(c));
      if (isSelected && UI_THEMES_META[tid]) {
        UI_THEMES_META[tid].ringCls.forEach((c) => card.classList.add(c));
      }
    });
    document.querySelectorAll("[data-theme-badge]").forEach((badge) => {
      const tid = badge.getAttribute("data-theme-badge") || "";
      badge.classList.toggle("hidden", tid !== activeId);
    });
  }

  let lastRoonShelvesFetchTs = 0;

  function syncHifiRotaryKnobVisual(volNum, muted) {
    const v = Math.max(0, Math.min(100, Math.round(Number(volNum ?? 55))));
    const deg = (-135 + (v / 100) * 270).toFixed(1);
    const rotor = document.getElementById("hifi-knob-rotor");
    if (rotor) {
      rotor.setAttribute("transform", `rotate(${deg} 100 90)`);
    }
    const knobSvg = document.getElementById("hifi-rotary-knob");
    if (knobSvg) {
      knobSvg.setAttribute("aria-valuenow", String(v));
    }
    const hifiSlider = document.getElementById("hifi-master-slider");
    if (hifiSlider && document.activeElement !== hifiSlider) {
      hifiSlider.value = String(v);
    }
    const hifiDb = document.getElementById("hifi-master-db");
    if (hifiDb) {
      const dbStr = muted || v <= 0 ? "-∞ dB" : `${((v - 100) * 0.4).toFixed(0)} dB`;
      hifiDb.textContent = muted ? "MUTE / -∞ dB" : `${v}% / ${dbStr}`;
    }
  }

  async function refreshRoonEditorialShelves(force = false) {
    if (document.documentElement.dataset.theme !== "roon") return;
    if (!force && Date.now() - lastRoonShelvesFetchTs < 22000) return;
    lastRoonShelvesFetchTs = Date.now();

    try {
      const histRes = await apiRequest("/api/player/history").catch(() => null);
      const items = Array.isArray(histRes?.history)
        ? histRes.history
        : (Array.isArray(histRes?.items) ? histRes.items : []);
      const row = document.getElementById("roon-recent-history-row");
      if (row && items.length > 0) {
        clearChildren(row);
        items.slice(0, 5).forEach((it) => {
          const card = el(
            "button",
            "flex items-center gap-2.5 rounded-xl border border-stone-200/90 bg-white p-2.5 text-left shadow-sm transition hover:-translate-y-0.5 hover:border-stone-400"
          );
          card.type = "button";
          const img = document.createElement("img");
          img.src = it.artwork_url || "/static/icons/icon-192.png?v=7.9";
          img.alt = it.title || "Låt";
          img.loading = "lazy";
          img.className = "h-9 w-9 shrink-0 rounded-lg bg-stone-900 object-cover";
          const meta = el("div", "min-w-0 flex-1");
          meta.appendChild(el("p", "truncate text-xs font-extrabold text-stone-900", it.title || tx("Ukjent tittel", "Unknown title")));
          const subParts = [it.artist, it.station_name || it.station_or_album, it.time_str].filter(Boolean);
          meta.appendChild(el("p", "truncate text-[10px] text-stone-500", subParts.join(" • ") || "Midio Live"));
          card.appendChild(img);
          card.appendChild(meta);
          card.addEventListener("click", () => {
            document.getElementById("open-history-modal-btn")?.click();
          });
          row.appendChild(card);
        });
      }
    } catch (_e) {}

    // Oppdater CD / Musikkarkiv-sporrad i Roon hvis CD står i spilleren
    const strip = document.getElementById("roon-tracks-strip");
    const heading = document.getElementById("roon-tracks-heading");
    const disc = lastUsbCdStateCache?.disc;
    if (strip && lastUsbCdStateCache?.disc_present && Array.isArray(disc?.tracks) && disc.tracks.length > 0) {
      if (heading) {
        heading.textContent = `CD-spiller (${[disc.artist, disc.album].filter(Boolean).join(" – ") || "Audio CD"})`;
      }
      clearChildren(strip);
      disc.tracks.slice(0, 4).forEach((tr) => {
        const isCur = lastKnownStatus?.source === "cd" && Number(lastUsbCdStateCache.current_track) === Number(tr.number);
        const btn = el(
          "button",
          isCur
            ? "flex items-center justify-between gap-2 rounded-xl border border-stone-900 bg-[#faf8f4] px-3.5 py-2.5 text-left text-xs font-extrabold text-stone-900 shadow-sm"
            : "flex items-center justify-between gap-2 rounded-xl border border-stone-200/90 bg-white px-3.5 py-2.5 text-left text-xs font-bold text-stone-800 shadow-sm hover:border-stone-400"
        );
        btn.type = "button";
        const left = el("span", "truncate");
        left.appendChild(el("span", "mr-2 font-mono text-stone-400", String(tr.number).padStart(2, "0")));
        left.appendChild(document.createTextNode(`${tr.title || "Spor " + tr.number}${tr.duration_str ? " — " + tr.duration_str : ""}`));
        btn.appendChild(left);
        btn.appendChild(el("span", "shrink-0 text-stone-600", isCur ? "✦" : "▶"));
        btn.addEventListener("click", async () => {
          const res = await apiRequest("/api/player/cd/play", "POST", { track_num: tr.number }).catch(() => null);
          if (res?.usb_cd) renderUsbCdView(res.usb_cd);
          if (res?.status) renderStatus(res.status);
        });
        strip.appendChild(btn);
      });
    }
  }

  function applyUiTheme(themeId, persist = true) {
    const id = Object.prototype.hasOwnProperty.call(UI_THEMES_META, themeId) ? themeId : "spatial";
    document.documentElement.dataset.theme = id;
    const metaColor = document.getElementById("meta-theme-color");
    if (metaColor) {
      metaColor.setAttribute("content", UI_THEMES_META[id].themeColor);
    }
    syncThemePickerBadges(id);
    document.cookie = `midio_theme=${encodeURIComponent(id)}; path=/; max-age=31536000; SameSite=Lax`;

    if (persist) {
      lastLocalThemePickTs = Date.now();
      apiRequest("/api/player/theme", "POST", { theme: id }).catch(() => {});
    }

    try {
      lastThemeRoomsSignature = "";
      if (isHomeVuModuleVisible()) drawHifiRackVuMeters();
      updateBentoClock();
      if (id === "bento") fetchFamilyHubWidgetsIfNeeded(false);
      if (id === "roon") refreshRoonEditorialShelves(true);
      if (latestBentoWidgetsCache) syncBentoWidgetsFromSummary(latestBentoWidgetsCache);
      if (lastKnownStatus) syncThemeLivePanels(lastKnownStatus);
    } catch (_e) {}
  }

  function updateBentoClock() {
    const now = new Date();
    const hh = String(now.getHours()).padStart(2, "0");
    const mm = String(now.getMinutes()).padStart(2, "0");
    const ss = String(now.getSeconds()).padStart(2, "0");

    const hifiClock = document.getElementById("hifi-top-clock");
    if (hifiClock) hifiClock.textContent = `${hh}:${mm}:${ss}`;

    ["bento-clock", "bento-top-clock"].forEach((cid) => {
      const elClock = document.getElementById(cid);
      if (elClock) elClock.textContent = `${hh}:${mm}`;
    });

    const isEnLang = Boolean(window.MidioI18n && window.MidioI18n.isEn());
    const locale = isEnLang ? "en-GB" : "nb-NO";
    let formattedDate = tx("I dag", "Today");
    try {
      formattedDate = now.toLocaleDateString(locale, {
        weekday: "short",
        day: "numeric",
        month: "short",
      });
    } catch (_e) {}
    ["bento-date", "bento-top-date"].forEach((did) => {
      const elDate = document.getElementById(did);
      if (elDate) elDate.textContent = formattedDate;
    });
  }

  function updateBentoTemperatureCurve(baseTempC, hourlyList) {
    const linePath = document.getElementById("bento-temp-curve-line");
    const areaPath = document.getElementById("bento-temp-curve-area");
    if (!linePath || !areaPath) return;

    let temps = [];
    if (Array.isArray(hourlyList) && hourlyList.length >= 4) {
      temps = hourlyList.slice(0, 6).map((h) => Number(h.temp_c ?? h.temp ?? baseTempC ?? 6));
    } else {
      const t0 = Number.isFinite(Number(baseTempC)) ? Number(baseTempC) : 6;
      temps = [t0 + 0.6, t0 + 1.8, t0 + 1.1, t0 - 0.8, t0 - 1.9, t0 - 1.1];
    }
    while (temps.length < 6) temps.push(temps[temps.length - 1] ?? 6);

    const minT = Math.min(...temps) - 1.2;
    const maxT = Math.max(...temps) + 1.2;
    const span = Math.max(2.5, maxT - minT);
    const xs = [4, 54, 104, 154, 204, 256];
    const ys = temps.map((t) => Math.round(62 - ((t - minT) / span) * 48));

    let d = `M ${xs[0]} ${ys[0]}`;
    for (let i = 0; i < xs.length - 1; i++) {
      const cx1 = Math.round((xs[i] + xs[i + 1]) / 2);
      d += ` C ${cx1} ${ys[i]}, ${cx1} ${ys[i + 1]}, ${xs[i + 1]} ${ys[i + 1]}`;
    }
    linePath.setAttribute("d", d);
    areaPath.setAttribute("d", `${d} L 256 74 L 4 74 Z`);
  }

  function renderCalendarRowsInto(container, c, darkBentoStyle) {
    if (!container) return;
    const upcoming = Array.isArray(c?.upcoming) ? c.upcoming : [];
    clearChildren(container);
    if (upcoming.length > 0) {
      upcoming.slice(0, 4).forEach((ev, idx) => {
        const row = el(
          "div",
          darkBentoStyle
            ? "flex items-center gap-3 rounded-xl border border-slate-700/60 bg-[#141c2b] px-3 py-2.5"
            : "glass-inset flex items-center gap-2.5 rounded-xl px-3 py-2.5"
        );
        const badgeCls = ev.busy || idx === 1
          ? "shrink-0 rounded-full bg-amber-400 px-2.5 py-0.5 font-mono text-[10.5px] font-black text-zinc-950"
          : "shrink-0 rounded-full bg-emerald-400/25 border border-emerald-400/40 px-2.5 py-0.5 font-mono text-[10.5px] font-extrabold text-emerald-200";
        const when = `${ev.day_label || ""} ${ev.time_label || ""}`.trim() || tx("I dag", "Today");
        row.appendChild(el("span", badgeCls, when));
        row.appendChild(el("span", "truncate text-xs font-extrabold text-white", ev.summary || tx("Avtale", "Appointment")));
        container.appendChild(row);
      });
    } else {
      const emptyCard = el(
        "div",
        darkBentoStyle
          ? "rounded-xl border border-slate-700/60 bg-[#141c2b] px-3.5 py-2.5"
          : "glass-inset rounded-xl px-3.5 py-2.5"
      );
      const fallbackTxt =
        c && (c.headline || c.status_label)
          ? `${trB(c.status_label || "")}${c.headline ? " · " + c.headline : ""}`.trim()
          : tx("Ingen kommende avtaler registrert i dag", "No upcoming appointments today");
      emptyCard.appendChild(el("p", "truncate text-xs font-bold text-slate-300", fallbackTxt));
      container.appendChild(emptyCard);
    }
  }

  function syncBentoWidgetsFromSummary(widgets) {
    if (!widgets || typeof widgets !== "object") return;
    latestBentoWidgetsCache = widgets;
    const w = widgets.weather;
    const c = widgets.calendar;

    const famHeading = document.getElementById("bento-family-heading");
    if (famHeading) {
      famHeading.textContent = w?.place
        ? `${tx("Familiekalender & Yr", "Family Calendar & Yr")} ${w.place}`
        : tx("Familiekalender & Yr", "Family Calendar & Yr");
    }

    const tempStr = w && w.temp_c != null ? `${Number(w.temp_c).toFixed(0)}°C` : "--°C";
    const placeStr = w && w.place != null
      ? `${w.place}${w.summary ? " · " + trB(w.summary) : ""}`
      : tx("Yr Vær", "Yr Weather");

    ["bento-weather-temp", "extra-weather-temp"].forEach((id) => {
      const n = document.getElementById(id);
      if (n) n.textContent = tempStr;
    });
    ["bento-weather-pill", "extra-weather-pill"].forEach((id) => {
      const n = document.getElementById(id);
      if (n) n.textContent = placeStr;
    });

    updateBentoTemperatureCurve(w?.temp_c, w?.hourly || w?.forecast);
    renderCalendarRowsInto(document.getElementById("bento-cal-list"), c, true);
    renderCalendarRowsInto(document.getElementById("extra-cal-list"), c, false);
  }

  async function toggleSpeakerFromThemeCard(sp, dName) {
    if (pendingSpeakerOps.has(sp.id) || pendingRoomPresetId !== null) return;
    const targetSelected = !sp.selected;
    pendingSpeakerOps.set(sp.id, targetSelected ? "connecting" : "disconnecting");
    lastSpeakersSignature = "";
    lastThemeRoomsSignature = "";
    renderMultiroomSpeakers(latestSpeakersCache, latestMultiroomActive);
    if (lastKnownStatus) syncThemeLivePanels(lastKnownStatus);
    showProgressToast(
      targetSelected
        ? tx(`Kobler til «${dName}»...`, `Connecting to "${dName}"...`)
        : tx(`Kobler fra «${dName}»...`, `Disconnecting "${dName}"...`)
    );
    try {
      const res = await apiRequest("/api/player/speakers", "POST", {
        speaker_id: sp.id,
        selected: targetSelected,
      });
      pendingSpeakerOps.delete(sp.id);
      lastSpeakersSignature = "";
      lastThemeRoomsSignature = "";
      if (res.status) renderStatus(res.status);
      showToast(
        targetSelected
          ? tx(`Koblet til «${dName}»`, `Connected to "${dName}"`)
          : tx(`Koblet fra «${dName}»`, `Disconnected "${dName}"`)
      );
    } catch (err) {
      pendingSpeakerOps.delete(sp.id);
      lastSpeakersSignature = "";
      lastThemeRoomsSignature = "";
      if (lastKnownStatus) renderStatus(lastKnownStatus);
      showToast(err.message, true);
    }
  }

  function buildThemeSpeakerSlider(sp, valNode) {
    const slider = document.createElement("input");
    slider.type = "range";
    slider.min = "0";
    slider.max = "100";
    slider.value = String(sp.volume ?? 45);
    slider.disabled = !sp.selected;
    slider.className = sp.selected ? "hifi-range w-full" : "hifi-range w-full opacity-35";
    let timer = null;
    slider.addEventListener("input", () => {
      speakerSliderBusyUntil = Date.now() + 1800;
      const v = Number(slider.value);
      if (valNode) valNode.textContent = `${v}%`;
      if (timer) clearTimeout(timer);
      timer = setTimeout(() => {
        apiRequest("/api/player/speakers", "POST", {
          speaker_id: sp.id,
          volume: v,
        }).catch(() => {});
      }, 140);
    });
    return slider;
  }

  function syncThemeLivePanels(status) {
    if (!status) return;
    if (
      status.ui_theme &&
      Object.prototype.hasOwnProperty.call(UI_THEMES_META, status.ui_theme) &&
      status.ui_theme !== document.documentElement.dataset.theme &&
      Date.now() - lastLocalThemePickTs > 3500
    ) {
      applyUiTheme(status.ui_theme, false);
    }

    const playing = Boolean(status.playing) && (status.source || "idle") !== "idle";
    const ssInfo = status.atmosphere?.soundscape || {};
    const ssOnlyActive = !playing && Boolean(ssInfo.active);
    const anyAudio = playing || ssOnlyActive;
    const src = String(status.source || "idle").toLowerCase();
    const st = status.station || {};
    const tr = status.track || {};
    const liveNowTitle = anyAudio ? readMarqueePlainText(document.getElementById("now-title")) : "";
    const liveNowArtist = anyAudio ? readMarqueePlainText(document.getElementById("now-artist")) : "";
    const titleText = anyAudio
      ? (liveNowTitle || tr.title || st.name || ssInfo.label || tx("Spiller nå", "Now Playing"))
      : tx("Klar til avspilling", "Ready to play");
    const subText = anyAudio
      ? (liveNowArtist || tr.artist || st.subtitle || st.name || (ssOnlyActive ? tx("Nordisk Lydlandskap", "Nordic Soundscape") : ""))
      : tx("Velg en favorittkanal, CD-plate, podkast eller tapsfri FLAC", "Choose a favorite station, CD, podcast, or lossless FLAC");
    const artSrc =
      document.getElementById("fs-backdrop-img")?.getAttribute("data-art-src") ||
      "/static/icons/icon-512.png?v=7.9";

    // Marker aktiv favorittkanal på tvers av Nordic, Hi-Fi Rack, Roon og Bento
    const activeSlug = playing && src === "radio" ? String(st.slug || "") : "";
    document.querySelectorAll("[data-theme-fav-slug]").forEach((elBtn) => {
      const isCur = Boolean(activeSlug && elBtn.getAttribute("data-theme-fav-slug") === activeSlug);
      elBtn.classList.toggle("is-playing", isCur);
    });

    // Coverbilder i Spatial (inkl. flytende mini-spiller), Nordic, Roon (inkl. obsidianspiller) og Bento
    [
      "spatial-hero-cover",
      "spatial-hero-backdrop",
      "spatial-mini-cover",
      "nordic-cover-img",
      "roon-cover-img",
      "roon-bar-cover",
      "bento-cover-img",
    ].forEach((imgId) => {
      const im = document.getElementById(imgId);
      if (im && im.getAttribute("src") !== artSrc) {
        im.setAttribute("src", artSrc);
      }
    });

    const activeSpkList = Array.isArray(status.airplay_speakers)
      ? status.airplay_speakers.filter((s) => s.selected)
      : [];
    const activeRoomSummary =
      activeSpkList.length > 1
        ? `${trB(activeSpkList[0].name || "Rom")} +${activeSpkList.length - 1}`
        : activeSpkList.length === 1
          ? `${trB(activeSpkList[0].name || "Rom")} • ${activeSpkList[0].volume ?? 45}%`
          : `${tx("Lokal Hi-Fi", "Local Hi-Fi")} • ${Number(status.volume ?? 55)}%`;

    const posSec = Number(status.position_sec ?? tr.position_sec ?? 0);
    const durSec = Number(status.duration_sec ?? tr.duration_sec ?? 0);
    const hasTimeline = anyAudio && durSec > 1;
    const fmtMmSs = (sec) => {
      const s = Math.max(0, Math.floor(Number(sec) || 0));
      const m = Math.floor(s / 60);
      const r = String(s % 60).padStart(2, "0");
      return `${m}:${r}`;
    };
    const pctVal = hasTimeline ? Math.min(100, Math.max(0, (posSec / durSec) * 100)) : (anyAudio ? 100 : 0);

    // 0A. Spatial Glass Flytende Mini-spiller rett over dokken (som i theme-spatial.jpg)
    const miniTitle = document.getElementById("spatial-mini-title");
    const miniRooms = document.getElementById("spatial-mini-rooms-label");
    if (miniTitle) {
      miniTitle.textContent = anyAudio && subText && subText !== titleText
        ? `${titleText} – ${subText}`
        : titleText;
    }
    if (miniRooms) {
      miniRooms.textContent = activeRoomSummary;
    }
    document.getElementById("spatial-mini-play-icon")?.classList.toggle("hidden", anyAudio);
    document.getElementById("spatial-mini-pause-icon")?.classList.toggle("hidden", !anyAudio);

    // 0. Spatial Glass valgfri «Spiller nå & Volum/Rom»-cockpit
    const spTitle = document.getElementById("spatial-hero-title");
    const spSub = document.getElementById("spatial-hero-sub");
    const spBadge = document.getElementById("spatial-hero-badge");
    const spDot = document.getElementById("spatial-hero-dot");
    const spPlayLbl = document.getElementById("spatial-hero-play-label");
    const spNrkBtn = document.getElementById("spatial-hero-nrk-restart");
    const spVolSlider = document.getElementById("spatial-hero-vol-slider");
    const spVolVal = document.getElementById("spatial-hero-vol-val");
    if (spTitle) spTitle.textContent = titleText;
    if (spSub) spSub.textContent = subText;
    if (spBadge) {
      if (playing && src === "radio" && st.codec) {
        spBadge.textContent = `RADIO • ${String(st.codec).toUpperCase()}${st.bitrate ? " " + st.bitrate + "K" : ""}`;
      } else if (anyAudio) {
        spBadge.textContent = ssOnlyActive ? "ATMOSFÆRE" : src.toUpperCase();
      } else {
        spBadge.textContent = tx("KLAR", "READY");
      }
    }
    if (spDot) {
      spDot.className = anyAudio
        ? "h-1.5 w-1.5 rounded-full bg-emerald-400 shadow-[0_0_8px_rgba(52,211,153,0.95)]"
        : "h-1.5 w-1.5 rounded-full bg-zinc-400";
    }
    document.getElementById("spatial-hero-play-icon")?.classList.toggle("hidden", anyAudio);
    document.getElementById("spatial-hero-stop-icon")?.classList.toggle("hidden", !anyAudio);
    if (spPlayLbl) {
      spPlayLbl.textContent = anyAudio ? tx("Stopp", "Stop") : tx("Spill favoritt", "Play favorite");
    }
    if (spNrkBtn) {
      const isNrkNow = playing && src === "radio" && Boolean(st.nrk_channel_id || st.category === "nrk");
      spNrkBtn.classList.toggle("hidden", !isNrkNow);
    }
    const spVolNum = Number(status.volume ?? 55);
    const spMuted = Boolean(status.muted);
    if (spVolSlider && document.activeElement !== spVolSlider) {
      spVolSlider.value = String(spVolNum);
    }
    if (spVolVal) {
      spVolVal.textContent = spMuted ? tx("Demp", "Mute") : `${spVolNum}%`;
    }
    document.getElementById("spatial-mute-off")?.classList.toggle("hidden", spMuted);
    document.getElementById("spatial-mute-on")?.classList.toggle("hidden", !spMuted);

    // 1. Nordic Editorial live-felter + fremdriftslinje
    const nTitle = document.getElementById("nordic-track-title");
    const nSub = document.getElementById("nordic-track-sub");
    const nCodec = document.getElementById("nordic-codec-pill");
    const nCdSub = document.getElementById("nordic-cd-sub");
    const nProg = document.getElementById("nordic-progress-bar");
    const nPos = document.getElementById("nordic-pos-lbl");
    const nDur = document.getElementById("nordic-dur-lbl");
    if (nTitle) nTitle.textContent = titleText;
    if (nSub) nSub.textContent = subText;
    if (nCodec) {
      nCodec.textContent = playing
        ? (st.codec ? `${String(st.codec).toUpperCase()}${st.bitrate ? " • " + st.bitrate + "K" : ""}` : "16-BIT PCM")
        : "STANDBY";
    }
    if (nProg) nProg.value = pctVal;
    if (nPos) nPos.textContent = hasTimeline ? fmtMmSs(posSec) : (anyAudio ? "LIVE" : "0:00");
    if (nDur) nDur.textContent = hasTimeline ? fmtMmSs(durSec) : (anyAudio ? (st.codec || "PCM").toUpperCase() : "0:00");
    if (nCdSub) {
      const cdDisc = status.usb_cd?.disc;
      const dvdDisc = (status.dvd || movieState.dvd)?.disc;
      const hasDvdNow = Boolean((status.dvd || movieState.dvd)?.disc_present && dvdDisc);
      nCdSub.textContent = status.usb_cd?.disc_present && cdDisc
        ? `${cdDisc.artist || "Lyd-CD"} – ${cdDisc.album || ""}`
        : hasDvdNow
          ? `DVD • ${dvdDisc.title || "DVD-Video"}`
          : tx("Optisk drivverk • Klar", "Optical drive • Ready");
    }
    document.getElementById("nordic-play-icon")?.classList.toggle("hidden", anyAudio);
    document.getElementById("nordic-stop-icon")?.classList.toggle("hidden", !anyAudio);

    // 3. Hi-Fi Studio Rack VFD-skjerm, opplyste maskinvaretaster, Dreiehjul & Matrisekonsoll
    const vfdTop = document.getElementById("hifi-vfd-top");
    const vfdTitle = document.getElementById("hifi-vfd-title");
    const readoutEl = document.getElementById("hifi-rack-readout");
    const hifiStreamTop = document.getElementById("hifi-top-stream-state");
    if (hifiStreamTop) {
      hifiStreamTop.textContent = anyAudio ? "STREAMING" : "STANDBY";
      hifiStreamTop.className = anyAudio
        ? "hidden rounded border border-emerald-500/40 bg-[#07110d] px-2 py-1 text-emerald-300 sm:inline-block"
        : "hidden rounded border border-zinc-700/80 bg-[#07090d] px-2 py-1 text-amber-300 sm:inline-block";
    }
    if (vfdTop) {
      vfdTop.textContent = anyAudio
        ? `NOW PLAYING: ${(subText || src).toUpperCase()}`
        : "NOW PLAYING: STANDBY • SELECT SOURCE KEY";
    }
    if (vfdTitle) {
      const timeSuffix = hasTimeline ? ` • ${fmtMmSs(posSec)} / ${fmtMmSs(durSec)}` : "";
      vfdTitle.textContent = anyAudio ? `${titleText.toUpperCase()}${timeSuffix}` : "00. KLAR TIL AVSPILLING";
    }
    if (readoutEl) {
      if (!anyAudio) {
        readoutEl.textContent = "44.1 KHZ / 16-BIT / 1411 KBPS • FLAC LOSSLESS";
      } else if (ssOnlyActive) {
        readoutEl.textContent = "NORDIC SOUNDSCAPE • 24 KHZ / 16-BIT DSP";
      } else if (src === "cd") {
        readoutEl.textContent = "44.1 KHZ / 16-BIT / 1411 KBPS • CDDA OPTISK";
      } else if (src === "library" || src === "nas") {
        const codec = String(st.codec || tr.codec || "FLAC").toUpperCase();
        readoutEl.textContent = `44.1 KHZ / 16-BIT • ${codec} LOSSLESS`;
      } else if (src === "radio") {
        const codec = String(st.codec || "AAC").toUpperCase();
        const br = st.bitrate ? `${st.bitrate} KBPS` : "LIVE";
        readoutEl.textContent = `${codec} / ${br} • DIREKTESTRØM`;
      } else if (src === "podcast") {
        readoutEl.textContent = "PODKAST • 44.1 KHZ • STEREO";
      } else if (src === "line_in" || src === "linein") {
        readoutEl.textContent = "USB PHONO ADC • 44.1 KHZ / 16-BIT";
      } else if (src === "dab_fm" || src === "rtlsdr") {
        readoutEl.textContent = "DAB+ / FM TUNER • STEREO";
      } else {
        readoutEl.textContent = "PCM 44.1 KHZ / 16-BIT / STEREO";
      }
    }
    const hifiSrcMap = {
      radio: "radio",
      alarm: "radio",
      cd: "cd",
      line_in: "vinyl",
      linein: "vinyl",
      podcast: "podcast",
      library: "local",
      nas: "local",
      dab_fm: "dab",
      rtlsdr: "dab",
      video: "tv",
      screencast: "tv",
      webrtc: "tv",
      miracast: "tv",
    };
    const activeHifiKey = playing ? (hifiSrcMap[src] || "radio") : "radio";
    document.querySelectorAll("[data-hifi-src]").forEach((btn) => {
      btn.classList.toggle("is-lit", btn.getAttribute("data-hifi-src") === activeHifiKey);
    });
    const volNum = Number(status.volume ?? 55);
    const muted = Boolean(status.muted);
    syncHifiRotaryKnobVisual(volNum, muted);
    document.getElementById("hifi-mute-btn")?.classList.toggle("is-lit", muted);
    const loudnessActive = document.getElementById("loudness-toggle-btn")?.getAttribute("aria-pressed") === "true";
    document.getElementById("hifi-loudness-btn")?.classList.toggle("is-lit", loudnessActive);

    // Oppdater Hi-Fi spormatrise med faktiske CD-spor når en lyd-CD står i spilleren
    const matrixBody = document.getElementById("hifi-track-matrix-body");
    const matrixHead = document.getElementById("hifi-console-heading");
    const cdTracks = status.usb_cd?.disc_present && Array.isArray(status.usb_cd?.disc?.tracks)
      ? status.usb_cd.disc.tracks
      : null;
    if (matrixBody && cdTracks && cdTracks.length > 0) {
      const cdSig = `cd:${status.usb_cd.disc?.album || ""}:${status.usb_cd.current_track || 0}:${src}:${playing}`;
      if (matrixBody.dataset.matrixSig !== cdSig) {
        matrixBody.dataset.matrixSig = cdSig;
        if (!matrixBody.dataset.radioHtmlSaved) {
          matrixBody.dataset.radioHtmlSaved = "1";
          matrixBody._savedRadioNodes = Array.from(matrixBody.childNodes).map((n) => n.cloneNode(true));
        }
        const d = status.usb_cd.disc || {};
        if (matrixHead) {
          matrixHead.textContent = `ALBUM: ${(d.album || "AUDIO CD").toUpperCase()} — ${(d.artist || "OPTICAL").toUpperCase()} | 16-BIT PCM`;
        }
        clearChildren(matrixBody);
        cdTracks.forEach((tItem) => {
          const isCurTrk = playing && src === "cd" && Number(status.usb_cd.current_track) === Number(tItem.number);
          const rowBtn = el(
            "button",
            `hifi-console-row grid w-full grid-cols-12 items-center px-3 py-2.5 text-left font-mono text-xs transition hover:bg-white/[0.05]${isCurTrk ? " is-playing" : ""}`
          );
          rowBtn.type = "button";
          rowBtn.appendChild(el("span", "col-span-1 text-[11px] text-zinc-500", String(tItem.number).padStart(2, "0")));
          rowBtn.appendChild(el("span", "col-span-5 truncate font-bold text-zinc-100 sm:col-span-4", tItem.title || `Track ${tItem.number}`));
          rowBtn.appendChild(el("span", "col-span-3 hidden truncate text-[11px] text-zinc-400 sm:block", d.artist || "Audio CD"));
          rowBtn.appendChild(el("span", "col-span-3 text-right text-[11px] text-zinc-300 sm:col-span-2", "1411 kbps"));
          rowBtn.appendChild(
            el(
              "span",
              "col-span-3 flex items-center justify-end gap-1.5 text-right text-[10px] font-bold text-emerald-400 sm:col-span-2",
              isCurTrk ? "PLAYING 🔊" : `${tItem.duration_str || ""} ▶`
            )
          );
          rowBtn.addEventListener("click", async () => {
            const res = await apiRequest("/api/player/cd/play", "POST", { track_num: tItem.number }).catch(() => null);
            if (res?.usb_cd) renderUsbCdView(res.usb_cd);
            if (res?.status) renderStatus(res.status);
          });
          matrixBody.appendChild(rowBtn);
        });
      }
    } else if (matrixBody && matrixBody.dataset.matrixSig?.startsWith("cd:") && matrixBody._savedRadioNodes) {
      matrixBody.dataset.matrixSig = "radio";
      if (matrixHead) matrixHead.textContent = "DIRECT PRESET & FLAC ARCHIVE";
      clearChildren(matrixBody);
      matrixBody._savedRadioNodes.forEach((n) => matrixBody.appendChild(n.cloneNode(true)));
    }

    // 4. Roon Editorial Magazine live-oppslag + TEKST / LIVE + Mørk Obsidianspiller nederst
    const rEyebrow = document.getElementById("roon-eyebrow");
    const rTitle = document.getElementById("roon-track-title");
    const rArtist = document.getElementById("roon-track-artist");
    const rSrc = document.getElementById("roon-pill-source");
    const rQual = document.getElementById("roon-pill-quality");
    const rRooms = document.getElementById("roon-pill-rooms");
    const rPlayLbl = document.getElementById("roon-play-label");
    const rNote = document.getElementById("roon-live-note");
    if (rEyebrow) rEyebrow.textContent = playing ? `SPILLER NÅ • ${src.toUpperCase()}` : "REDAKSJONELL OVERSIKT • HI-FI";
    if (rTitle) rTitle.textContent = titleText;
    if (rArtist) rArtist.textContent = subText;
    if (rSrc) rSrc.textContent = playing ? src.toUpperCase() : tx("Klar", "Ready");
    const liveTech = playing ? (document.getElementById("stream-tech-badge")?.textContent || "").trim() : "";
    if (rQual) {
      rQual.textContent = liveTech || "16-bit / 44.1 kHz";
    }
    const activeRoomsCount = activeSpkList.length;
    if (rRooms) {
      rRooms.textContent = activeRoomsCount > 0
        ? `${activeRoomSummary} →`
        : tx("Velg rom →", "Select rooms →");
    }
    if (rPlayLbl) {
      rPlayLbl.textContent = anyAudio ? tx("■ Stopp", "■ Stop") : tx("▶ Spill", "▶ Play");
    }
    if (rNote) {
      if (playing && tr.album) {
        rNote.textContent = `${titleText} — ${subText} (${tr.album}). Strømmes tapsfritt i valgte soner med direkte lydbehandling.`;
      } else if (playing) {
        rNote.textContent = `${titleText} · ${subText}. Trykk på omslaget for fullskjerms sangtekster, analoge VU-metere eller 3D-spektrum.`;
      } else {
        rNote.textContent = tx(
          "Midio strømmer tapsfri lyd til AirPlay 2, HDMI og lokale Hi-Fi-utganger med synkroniserte sangtekster og direkte programoversikt.",
          "Midio streams lossless audio to AirPlay 2, HDMI and local Hi-Fi outputs with synced lyrics and live program guide."
        );
      }
    }

    // Roon høyre «TEKST / LIVE»-boks (synkronisert sangtekst eller live kanalinfo)
    const rLyricsBox = document.getElementById("roon-lyrics-live-box");
    if (rLyricsBox) {
      const lyrLines = Array.isArray(liveLyricsState?.lines) ? liveLyricsState.lines : [];
      if (anyAudio && lyrLines.length > 0) {
        const curIdx = Math.max(0, Number(liveLyricsState.activeIdx ?? 0));
        const startIdx = Math.max(0, Math.min(curIdx - 2, Math.max(0, lyrLines.length - 5)));
        const slice = lyrLines.slice(startIdx, startIdx + 5);
        const lyrSig = `lyr:${startIdx}:${curIdx}:${slice.map((l) => l.text).join("|")}`;
        if (rLyricsBox.dataset.lyrSig !== lyrSig) {
          rLyricsBox.dataset.lyrSig = lyrSig;
          clearChildren(rLyricsBox);
          slice.forEach((ln, i) => {
            const isActiveLine = startIdx + i === curIdx;
            rLyricsBox.appendChild(
              el(
                "p",
                isActiveLine ? "font-extrabold text-stone-900" : "text-stone-600",
                isActiveLine ? `✦ ${ln.text}` : ln.text
              )
            );
          });
        }
      } else {
        const fallbackSig = `info:${anyAudio}:${titleText}:${subText}:${activeRoomSummary}`;
        if (rLyricsBox.dataset.lyrSig !== fallbackSig) {
          rLyricsBox.dataset.lyrSig = fallbackSig;
          clearChildren(rLyricsBox);
          if (anyAudio) {
            rLyricsBox.appendChild(el("p", "text-stone-500", `${tx("Aktiv kilde", "Active source")}: ${src.toUpperCase()}`));
            rLyricsBox.appendChild(el("p", "font-extrabold text-stone-900", `✦ ${titleText}`));
            if (subText) rLyricsBox.appendChild(el("p", "text-stone-700", subText));
            rLyricsBox.appendChild(el("p", "text-stone-500", `${tx("Soner", "Zones")}: ${activeRoomSummary}`));
          } else {
            rLyricsBox.appendChild(el("p", "text-stone-600", tx("Velg en kanal eller plate for å se direkte sangtekst og programdetaljer.", "Choose a station or disc to view live lyrics and program details.")));
            rLyricsBox.appendChild(el("p", "font-extrabold text-stone-900", `✦ ${tx("Tapsfri multirom-strømming står klar", "Lossless multi-room streaming ready")}`));
            rLyricsBox.appendChild(el("p", "text-stone-500", `${tx("Soner", "Zones")}: ${activeRoomSummary}`));
          }
        }
      }
    }

    // Roon Mørk Obsidianspiller nederst
    const rbTitle = document.getElementById("roon-bar-title");
    const rbSub = document.getElementById("roon-bar-sub");
    const rbBadge = document.getElementById("roon-bar-badge");
    const rbPos = document.getElementById("roon-bar-pos");
    const rbDur = document.getElementById("roon-bar-dur");
    const rbProg = document.getElementById("roon-bar-progress");
    const rbVol = document.getElementById("roon-bar-vol");
    const rbTech = document.getElementById("roon-bar-tech");
    if (rbTitle) rbTitle.textContent = titleText;
    if (rbSub) rbSub.textContent = subText;
    if (rbBadge) rbBadge.textContent = playing && st.codec ? String(st.codec).toUpperCase() : "Lossless";
    document.getElementById("roon-bar-play-icon")?.classList.toggle("hidden", anyAudio);
    document.getElementById("roon-bar-pause-icon")?.classList.toggle("hidden", !anyAudio);
    if (rbPos) rbPos.textContent = hasTimeline ? fmtMmSs(posSec) : (anyAudio ? "LIVE" : "0:00");
    if (rbDur) rbDur.textContent = hasTimeline ? fmtMmSs(durSec) : (anyAudio ? "STREAM" : "0:00");
    if (rbProg) rbProg.value = pctVal;
    if (rbVol && document.activeElement !== rbVol) rbVol.value = String(volNum);
    if (rbTech) rbTech.textContent = liveTech || "PCM 16/44.1";
    if (document.documentElement.dataset.theme === "roon") {
      refreshRoonEditorialShelves(false);
    }

    // 5. Familie Bento-Hub «Spiller nå»
    const bTitle = document.getElementById("bento-now-title");
    const bSub = document.getElementById("bento-now-sub");
    const bDot = document.getElementById("bento-live-dot");
    if (bTitle) bTitle.textContent = titleText;
    if (bSub) bSub.textContent = subText;
    if (bDot) {
      bDot.className = playing
        ? "h-2.5 w-2.5 rounded-full bg-amber-400 shadow-[0_0_10px_rgba(245,158,11,0.95)]"
        : "h-2.5 w-2.5 rounded-full bg-slate-600";
    }
    document.getElementById("bento-play-icon")?.classList.toggle("hidden", anyAudio);
    document.getElementById("bento-stop-icon")?.classList.toggle("hidden", !anyAudio);
    const activeBentoTab = src === "cd" ? "cd" : src === "podcast" ? "podcasts" : (src === "library" || src === "nas" || src === "line_in") ? "local" : "radio";
    document.querySelectorAll("[data-bento-jump]").forEach((btn) => {
      const sel = btn.getAttribute("data-bento-jump") === activeBentoTab;
      btn.classList.toggle("is-active", sel);
    });

    // Felles rom-miksere for Nordic (#nordic-rooms-list), Hi-Fi Rack vertikale studio-fadere (#hifi-zone-mixer) og Bento (#bento-rooms-strip)
    if (Array.isArray(status.airplay_speakers) && Date.now() >= speakerSliderBusyUntil) {
      const speakers = status.airplay_speakers;
      const sig = speakers
        .map((s) => `${s.id}:${s.selected ? 1 : 0}:${s.volume ?? ""}:${pendingSpeakerOps.get(s.id) || ""}`)
        .join("|");
      if (sig !== lastThemeRoomsSignature) {
        lastThemeRoomsSignature = sig;

        // A) Nordic Rom & Volum (høyttalerikon + romnavn + % til høyre + varmbronse horisontal slider)
        const nordicWrap = document.getElementById("nordic-rooms-list");
        if (nordicWrap) {
          clearChildren(nordicWrap);
          speakers.forEach((sp) => {
            const active = Boolean(sp.selected);
            const dName = trB(sp.name || sp.id);
            const card = el(
              "div",
              active
                ? "rounded-lg border border-white/[0.08] bg-[#161920] px-3 py-2.5"
                : "rounded-lg border border-white/[0.05] bg-black/25 px-3 py-2"
            );
            const top = el("div", "flex items-center justify-between gap-2");
            const toggleBtn = el("button", "flex min-w-0 flex-1 items-center gap-2 text-left");
            toggleBtn.type = "button";
            toggleBtn.appendChild(createSpeakerIconSvg(active, active ? "h-3.5 w-3.5 shrink-0 text-[#e3b973]" : "h-3.5 w-3.5 shrink-0 text-zinc-500"));
            toggleBtn.appendChild(el("span", "truncate text-xs font-bold text-white", dName));
            toggleBtn.addEventListener("click", () => toggleSpeakerFromThemeCard(sp, dName));
            const valLbl = el("span", "shrink-0 font-mono text-[11px] font-bold text-zinc-400", active ? `${sp.volume ?? 45}%` : tx("Av", "Off"));
            top.appendChild(toggleBtn);
            top.appendChild(valLbl);
            card.appendChild(top);
            const sWrap = el("div", "mt-1.5");
            sWrap.appendChild(buildThemeSpeakerSlider(sp, valLbl));
            card.appendChild(sWrap);
            nordicWrap.appendChild(card);
          });
        }

        // B) Hi-Fi Studio Rack Multi-Room Zone Mixer (4 vertikale studio-mikserkanaler side-om-side som i theme-hifi.jpg!)
        const hifiWrap = document.getElementById("hifi-zone-mixer");
        if (hifiWrap) {
          clearChildren(hifiWrap);
          const sortedForMixer = speakers
            .slice()
            .sort((a, b) => Number(Boolean(b.selected)) - Number(Boolean(a.selected)))
            .slice(0, 6);
          sortedForMixer.forEach((sp, chIdx) => {
            const active = Boolean(sp.selected);
            const rawName = trB(sp.name || sp.id);
            const dName = rawName.toUpperCase();
            const strip = el(
              "div",
              "flex min-w-[4.15rem] flex-1 flex-col items-center justify-between rounded-sm border border-white/[0.08] bg-[#090b10] px-1.5 py-2 font-mono"
            );

            // Topp digital LED-avlesning (34% gul / 82% cyan / MUTE rød)
            const ledCls = !active
              ? "w-full rounded-sm border border-rose-500/35 bg-[#16070a] py-0.5 text-center text-[10px] font-black text-rose-400"
              : chIdx === 3
                ? "w-full rounded-sm border border-cyan-400/35 bg-[#041217] py-0.5 text-center text-[10px] font-black text-cyan-300"
                : "w-full rounded-sm border border-amber-400/35 bg-black py-0.5 text-center text-[10px] font-black text-amber-300";
            const ledBox = el("div", ledCls, active ? `${sp.volume ?? 45}%` : "MUTE");
            strip.appendChild(ledBox);

            // Vertikal studio-fader med maskinert metallhette
            const slot = el("div", "hifi-fader-slot my-2");
            const vFader = document.createElement("input");
            vFader.type = "range";
            vFader.min = "0";
            vFader.max = "100";
            vFader.value = String(sp.volume ?? 45);
            vFader.disabled = !active;
            vFader.setAttribute("aria-label", rawName);
            vFader.className = active ? "hifi-vertical-fader" : "hifi-vertical-fader opacity-40";
            let fTimer = null;
            vFader.addEventListener("input", () => {
              speakerSliderBusyUntil = Date.now() + 1800;
              const v = Number(vFader.value);
              ledBox.textContent = `${v}%`;
              if (fTimer) clearTimeout(fTimer);
              fTimer = setTimeout(() => {
                apiRequest("/api/player/speakers", "POST", {
                  speaker_id: sp.id,
                  volume: v,
                }).catch(() => {});
              }, 140);
            });
            slot.appendChild(vFader);
            strip.appendChild(slot);

            // Romnavn + ACTIVE / MUTE knapp nederst på kanalen
            strip.appendChild(el("span", "w-full truncate text-center text-[9px] font-black tracking-tight text-zinc-200", dName));
            const stateBtn = el(
              "button",
              active
                ? "mt-1 w-full rounded-sm bg-emerald-500/15 py-0.5 text-center text-[8.5px] font-black text-emerald-300 hover:bg-emerald-500/25"
                : "mt-1 w-full rounded-sm bg-rose-500/15 py-0.5 text-center text-[8.5px] font-black text-rose-400 hover:bg-rose-500/25",
              active ? "SYNC" : "MUTE"
            );
            stateBtn.type = "button";
            stateBtn.addEventListener("click", () => toggleSpeakerFromThemeCard(sp, rawName));
            strip.appendChild(stateBtn);

            hifiWrap.appendChild(strip);
          });
        }

        // C) Familie Bento-Hub Rom & Volum (varmgul høyttalerknapp + volumglider kun på aktive rom)
        const bentoWrap = document.getElementById("bento-rooms-strip");
        if (bentoWrap) {
          clearChildren(bentoWrap);
          speakers.forEach((sp) => {
            const active = Boolean(sp.selected);
            const dName = trB(sp.name || sp.id);
            const card = el(
              "div",
              active
                ? "flex items-center gap-2.5 rounded-xl border border-amber-400/45 bg-[#1b2437] p-2.5"
                : "flex items-center gap-2.5 rounded-xl border border-slate-700/70 bg-[#161e2e] px-2.5 py-2"
            );
            const iconBtn = el(
              "button",
              active
                ? "bento-amber-cta flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-zinc-950 shadow"
                : "flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-slate-600/60 bg-[#0e1422] text-slate-400"
            );
            iconBtn.type = "button";
            iconBtn.appendChild(createSpeakerIconSvg(active, "h-3.5 w-3.5"));
            iconBtn.addEventListener("click", () => toggleSpeakerFromThemeCard(sp, dName));

            const mid = el("div", "min-w-0 flex-1");
            const head = el("div", "flex items-center justify-between gap-2");
            const nameBtn = el("button", "truncate text-left text-xs font-extrabold text-white", dName);
            nameBtn.type = "button";
            nameBtn.addEventListener("click", () => toggleSpeakerFromThemeCard(sp, dName));
            const pctLbl = el(
              "span",
              active ? "shrink-0 font-mono text-xs font-black text-amber-400" : "shrink-0 text-xs font-bold text-slate-500",
              active ? `${sp.volume ?? 45}%` : tx("Av", "Off")
            );
            head.appendChild(nameBtn);
            head.appendChild(pctLbl);
            mid.appendChild(head);
            if (active) {
              const barWrap = el("div", "mt-1.5");
              barWrap.appendChild(buildThemeSpeakerSlider(sp, pctLbl));
              mid.appendChild(barWrap);
            }

            card.appendChild(iconBtn);
            card.appendChild(mid);
            bentoWrap.appendChild(card);
          });
        }

        // D) Spatial Glass (Standard) Rom & Volum i hovedvisningen på iPad/Desktop
        const spatialWrap = document.getElementById("spatial-rooms-list");
        if (spatialWrap) {
          clearChildren(spatialWrap);
          if (speakers.length === 0) {
            const localRow = el(
              "div",
              "flex items-center justify-between gap-2 rounded-2xl border border-white/[0.07] bg-black/25 px-3 py-2"
            );
            const left = el("div", "flex min-w-0 items-center gap-2");
            left.appendChild(el("span", "h-2 w-2 shrink-0 rounded-full bg-emerald-400 shadow-[0_0_8px_rgba(52,211,153,0.85)]"));
            left.appendChild(
              el("span", "truncate text-xs font-bold text-zinc-200", tx("Lokal Hi-Fi / HDMI-utgang", "Local Hi-Fi / HDMI output"))
            );
            localRow.appendChild(left);
            localRow.appendChild(el("span", "font-mono text-[11px] font-bold text-emerald-300", tx("Aktiv", "Active")));
            spatialWrap.appendChild(localRow);
          } else {
            speakers.forEach((sp) => {
              const active = Boolean(sp.selected);
              const dName = trB(sp.name || sp.id);
              const card = el(
                "div",
                active
                  ? "flex items-center gap-2.5 rounded-2xl border border-amber-400/35 bg-amber-500/[0.08] px-3 py-2"
                  : "flex items-center gap-2.5 rounded-2xl border border-white/[0.07] bg-black/25 px-3 py-2"
              );
              const toggleBtn = el(
                "button",
                active
                  ? "flex h-8 w-8 shrink-0 items-center justify-center rounded-xl bg-amber-400 text-zinc-950 shadow"
                  : "flex h-8 w-8 shrink-0 items-center justify-center rounded-xl border border-white/10 bg-white/[0.05] text-zinc-400"
              );
              toggleBtn.type = "button";
              toggleBtn.appendChild(createSpeakerIconSvg(active, "h-3.5 w-3.5"));
              toggleBtn.addEventListener("click", () => toggleSpeakerFromThemeCard(sp, dName));

              const mid = el("div", "min-w-0 flex-1");
              const head = el("div", "flex items-center justify-between gap-2");
              const nameBtn = el("button", "truncate text-left text-xs font-extrabold text-white", dName);
              nameBtn.type = "button";
              nameBtn.addEventListener("click", () => toggleSpeakerFromThemeCard(sp, dName));
              const pctLbl = el(
                "span",
                active ? "font-mono text-[11px] font-black text-amber-300" : "text-[11px] font-semibold text-zinc-500",
                active ? `${sp.volume ?? 45}%` : tx("Av", "Off")
              );
              head.appendChild(nameBtn);
              head.appendChild(pctLbl);
              mid.appendChild(head);
              if (active) {
                const barWrap = el("div", "mt-1");
                barWrap.appendChild(buildThemeSpeakerSlider(sp, pctLbl));
                mid.appendChild(barWrap);
              }

              card.appendChild(toggleBtn);
              card.appendChild(mid);
              spatialWrap.appendChild(card);
            });
          }
        }
      }
    }
  }

  function bindEighthGenerationControls() {
    setInterval(tickLiveLyricsHighlight, 180);

    // 1. Vinyl-ID
    document.getElementById("fs-vinyl-id-btn")?.addEventListener("click", async () => {
      try {
        showProgressToast(tx("Lytter til vinylplaten i 8 sek (Chromaprint)...", "Listening to vinyl record for 8s (Chromaprint)..."));
        const res = await apiRequest("/api/player/vinyl-id/identify", "POST", {});
        if (res.status) renderStatus(res.status);
        showToast(tx("Vinyl-ID gjenkjenning startet!", "Vinyl-ID recognition started!"));
      } catch (err) {
        showToast(err.message, true);
      }
    });
    document.getElementById("vinyl-id-enable-cb")?.addEventListener("change", async (ev) => {
      try {
        await apiRequest("/api/admin/vinyl-id", "POST", { enabled: Boolean(ev.target.checked) });
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // 2. Live Lyrics tidsjustering (-0.5s / +0.5s)
    const adjustLyricsOffset = async (delta) => {
      const next = Math.round((liveLyricsState.offsetSec + delta) * 10) / 10;
      liveLyricsState.offsetSec = next;
      const offLbl = document.getElementById("fs-lyr-offset-lbl");
      if (offLbl) offLbl.textContent = `${next >= 0 ? "+" : ""}${next.toFixed(1)}s`;
      await apiRequest("/api/player/lyrics/offset", "POST", { offset_sec: next }).catch(() => {});
    };
    document.getElementById("fs-lyr-minus-btn")?.addEventListener("click", () => adjustLyricsOffset(-0.5));
    document.getElementById("fs-lyr-plus-btn")?.addEventListener("click", () => adjustLyricsOffset(0.5));

    // 3. 2.1 Aktivt Subwoofer-delefilter (24 dB/okt Linkwitz-Riley)
    document.getElementById("xover-freq-input")?.addEventListener("input", (ev) => {
      const lbl = document.getElementById("xover-freq-val");
      if (lbl) lbl.textContent = `${ev.target.value} Hz`;
    });
    document.getElementById("xover-level-input")?.addEventListener("input", (ev) => {
      const v = Number(ev.target.value);
      const lbl = document.getElementById("xover-level-val");
      if (lbl) lbl.textContent = `${v > 0 ? "+" : ""}${v.toFixed(1)} dB`;
    });
    document.getElementById("xover-phase-btn")?.addEventListener("click", (ev) => {
      const btn = ev.currentTarget;
      const inv = btn.dataset.invert !== "1";
      btn.dataset.invert = inv ? "1" : "0";
      btn.textContent = inv ? "180°" : "0°";
    });
    const saveCrossover = async () => {
      const cfg = {
        enabled: Boolean(document.getElementById("xover-enable-cb")?.checked),
        sub_sink_name: document.getElementById("xover-sub-sink-select")?.value || "minijack",
        freq_hz: Number(document.getElementById("xover-freq-input")?.value || "80"),
        sub_level_db: Number(document.getElementById("xover-level-input")?.value || "0"),
        sub_phase_invert: document.getElementById("xover-phase-btn")?.dataset.invert === "1",
        highpass_mains: Boolean(document.getElementById("xover-hp-mains-cb")?.checked),
      };
      try {
        const res = await apiRequest("/api/player/eq/crossover", "POST", { config: cfg });
        if (res.dsp) renderEqAndDspState(res.dsp);
        if (res.status) renderStatus(res.status);
        showToast(tx("2.1 Linkwitz-Riley Subwoofer-delefilter oppdatert!", "2.1 Linkwitz-Riley Subwoofer Crossover updated!"));
      } catch (err) {
        showToast(err.message, true);
      }
    };
    document.getElementById("xover-apply-btn")?.addEventListener("click", saveCrossover);
    document.getElementById("xover-enable-cb")?.addEventListener("change", saveCrossover);

    // 4. Bibliotek underfaner (Lokalt FLAC / NAS / USB CD)
    document.querySelectorAll(".lib-subtab-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchLibrarySubtab(btn.getAttribute("data-lib-subtab") || "local"));
    });
    document.querySelectorAll(".nas-sec-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        activeNasSection = btn.getAttribute("data-nas-sec") || "recent";
        activeNasDetail = null;
        document.querySelectorAll(".nas-sec-btn").forEach((b) => {
          const act = b.getAttribute("data-nas-sec") === activeNasSection;
          b.className = act
            ? "nas-sec-btn rounded-lg bg-purple-500 px-3 py-1 text-xs font-extrabold text-zinc-950"
            : "nas-sec-btn rounded-lg px-3 py-1 text-xs font-bold text-zinc-300 hover:text-white";
        });
        loadNasLibrary("");
      });
    });
    document.getElementById("nas-back-btn")?.addEventListener("click", () => {
      activeNasDetail = null;
      loadNasLibrary("");
    });
    document.getElementById("nas-play-all-btn")?.addEventListener("click", async () => {
      if (!activeNasDetail) return;
      const payload = activeNasDetail.kind === "album" ? { album_id: activeNasDetail.id } : { playlist_id: activeNasDetail.id };
      try {
        const res = await apiRequest("/api/player/nas/play", "POST", payload);
        if (res.status) renderStatus(res.status);
        showToast(tx("Spiller hele albumet / spillelisten i kø!", "Playing full album / playlist!"));
      } catch (err) {
        showToast(err.message, true);
      }
    });
    document.getElementById("library-search")?.addEventListener("input", (ev) => {
      if (activeLibSubtab === "nas") {
        activeNasDetail = null;
        clearTimeout(bindEighthGenerationControls._nasT);
        bindEighthGenerationControls._nasT = setTimeout(() => loadNasLibrary(ev.target.value.trim()), 260);
      }
    });

    // 4A-2. Automatisk & manuell skanning av Musikk og Lydbøker
    document.getElementById("lib-user-rescan-btn")?.addEventListener("click", async () => {
      try {
        showToast(tx("Skanner etter ny musikk i bakgrunnen...", "Scanning for new music in background..."));
        await apiRequest("/api/player/library/rescan", "POST", {});
        const qVal = document.getElementById("library-search")?.value?.trim() || "";
        setTimeout(() => loadLocalLibrary(qVal), 1400);
        setTimeout(() => loadLocalLibrary(qVal), 4500);
      } catch (err) {
        showToast(err.message, true);
      }
    });
    document.getElementById("admin-media-scan-interval")?.addEventListener("change", async (ev) => {
      try {
        const res = await apiRequest("/api/admin/media-scan", "POST", { interval_mode: ev.target.value });
        if (res?.media_scan) renderAdminMediaScan(res.media_scan);
        showToast(tx("Intervall for automatisk skanning lagret.", "Automatic scan interval saved."));
      } catch (err) {
        showToast(err.message, true);
      }
    });
    document.getElementById("admin-media-scan-now-btn")?.addEventListener("click", async () => {
      try {
        showToast(tx("Starter bakgrunnsskanning av musikk og lydbøker...", "Starting background scan of music and audiobooks..."));
        const res = await apiRequest("/api/admin/media-scan", "POST", { run_now: true, target: "all" });
        if (res?.media_scan) renderAdminMediaScan(res.media_scan);
        loadAudiobooksOverview(false);
        const qVal = document.getElementById("library-search")?.value?.trim() || "";
        setTimeout(() => loadLocalLibrary(qVal), 1800);
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // 4B. SMB / Nettverksmappe for Musikk (under Innstillinger -> Lagring)
    document.querySelectorAll(".msmb-auth-mode-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        musicSmbState.formTouched = true;
        setMusicSmbAuthMode(btn.getAttribute("data-msmb-auth") || "anonymous");
      });
    });
    document.getElementById("music-smb-proto")?.addEventListener("change", () => {
      musicSmbState.formTouched = true;
      setMusicSmbAuthMode(musicSmbState.authMode);
    });
    document.getElementById("music-smb-host")?.addEventListener("blur", () => {
      autoSplitSmbUncInputs(
        document.getElementById("music-smb-host"),
        document.getElementById("music-smb-share"),
        document.getElementById("music-smb-subdir")
      );
    });
    document.getElementById("music-smb-form")?.addEventListener("input", () => {
      musicSmbState.formTouched = true;
    });
    document.getElementById("music-smb-form")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      autoSplitSmbUncInputs(
        document.getElementById("music-smb-host"),
        document.getElementById("music-smb-share"),
        document.getElementById("music-smb-subdir")
      );
      try {
        showToast(tx("Kobler til SMB-musikkmappe...", "Mounting SMB music share..."));
        const res = await apiRequest("/api/admin/music-smb", "POST", {
          enabled: true,
          protocol: document.getElementById("music-smb-proto")?.value || "smb",
          auth_mode: musicSmbState.authMode,
          host: document.getElementById("music-smb-host")?.value?.trim() || "",
          share: document.getElementById("music-smb-share")?.value?.trim() || "",
          subdir: document.getElementById("music-smb-subdir")?.value?.trim() || "",
          username: musicSmbState.authMode === "credentials" ? (document.getElementById("music-smb-user")?.value?.trim() || "") : "",
          password: musicSmbState.authMode === "credentials" ? (document.getElementById("music-smb-pass")?.value || "") : "",
          domain: musicSmbState.authMode === "credentials" ? (document.getElementById("music-smb-domain")?.value?.trim() || "") : "",
          smb_version: document.getElementById("music-smb-vers")?.value || "auto",
        });
        const pwInp = document.getElementById("music-smb-pass");
        if (pwInp) pwInp.value = "";
        musicSmbState.formTouched = false;
        renderMusicSmbSummary({ ...(res.smb || {}), mount: res.mount });
        showToast(tx("SMB-musikkmappe tilkoblet! Indekserer spor...", "SMB music share mounted! Indexing tracks..."));
        await loadLocalLibrary(document.getElementById("library-search")?.value?.trim() || "");
        if (activeLibSubtab === "nas") {
          await loadNasLibrary(document.getElementById("library-search")?.value?.trim() || "");
        }
      } catch (err) {
        showToast(err.message, true);
      }
    });
    document.getElementById("music-smb-unmount-btn")?.addEventListener("click", async () => {
      try {
        const res = await apiRequest("/api/admin/music-smb", "POST", {
          enabled: false,
          protocol: document.getElementById("music-smb-proto")?.value || "smb",
          auth_mode: musicSmbState.authMode,
          host: document.getElementById("music-smb-host")?.value?.trim() || "",
          share: document.getElementById("music-smb-share")?.value?.trim() || "",
          subdir: document.getElementById("music-smb-subdir")?.value?.trim() || "",
        });
        musicSmbState.formTouched = false;
        renderMusicSmbSummary({ ...(res.smb || {}), mount: { mounted: false } });
        showToast(tx("SMB-musikkmappe koblet fra.", "SMB music share unmounted."));
        await loadLocalLibrary(document.getElementById("library-search")?.value?.trim() || "");
        if (activeLibSubtab === "nas") {
          await loadNasLibrary(document.getElementById("library-search")?.value?.trim() || "");
        }
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // 5. USB CD-Spiller & FLAC-Ripper
    const playCdFromStart = async () => {
      try {
        const res = await apiRequest("/api/player/cd/play", "POST", { track_num: 1 });
        if (res.status) renderStatus(res.status);
      } catch (err) {
        showToast(err.message, true);
      }
    };
    const startCdRip = async () => {
      try {
        const res = await apiRequest("/api/player/cd/rip", "POST", {});
        if (res.usb_cd) renderUsbCdView(res.usb_cd);
        showToast(res.message || tx("Starter tapsfri FLAC-ripping...", "Starting lossless FLAC rip..."));
      } catch (err) {
        showToast(err.message, true);
      }
    };
    const ejectCdTray = async () => {
      const res = await apiRequest("/api/player/cd/eject", "POST", {}).catch(() => null);
      if (res?.usb_cd) renderUsbCdView(res.usb_cd);
      if (res?.status) renderStatus(res.status);
      showToast(res?.ok ? tx("Løser ut CD-skuff...", "Ejecting CD tray...") : tx("Kunne ikke løse ut CD-skuffen (sjekk USB-strøm).", "Could not eject CD tray (check USB power)."), !res?.ok);
    };
    const rescanCdDrive = async () => {
      showToast(tx("Leser USB CD-spiller...", "Scanning USB CD drive..."));
      const res = await apiRequest("/api/player/cd/rescan", "POST", {}).catch(() => null);
      if (res?.usb_cd) renderUsbCdView(res.usb_cd);
      if (res?.status) renderStatus(res.status);
    };

    const resumeCdPlayback = async () => {
      try {
        const res = await apiRequest("/api/player/cd/play", "POST", { resume: true });
        if (res.usb_cd) renderUsbCdView(res.usb_cd);
        if (res.status) renderStatus(res.status);
        showToast(tx("Fortsetter CD-avspilling der du slapp!", "Resuming CD playback where you left off!"));
      } catch (err) {
        showToast(err.message, true);
      }
    };
    const shareCdToFleet = async () => {
      try {
        showToast(tx("Kobler sammen Midio-boksene på LAN i tapsfri synk...", "Grouping LAN Midio boxes in lossless sync..."));
        const res = await apiRequest("/api/player/fleet/group", "POST", { enable: true });
        if (res.status) renderStatus(res.status);
        const names = Array.isArray(res.matched_speakers) && res.matched_speakers.length
          ? res.matched_speakers.join(", ")
          : tx("naboboksen", "peer box");
        showToast(tx(`Deler lyd og CD-cover tapsfritt til ${names}!`, `Sharing lossless audio & CD cover to ${names}!`));
      } catch (err) {
        showToast(err.message, true);
      }
    };

    document.getElementById("cd-resume-btn")?.addEventListener("click", resumeCdPlayback);
    document.getElementById("usb-cd-home-resume-btn")?.addEventListener("click", resumeCdPlayback);
    document.getElementById("cd-share-fleet-btn")?.addEventListener("click", shareCdToFleet);
    document.getElementById("usb-cd-home-share-btn")?.addEventListener("click", shareCdToFleet);
    document.getElementById("cd-shuffle-btn")?.addEventListener("click", async (ev) => {
      const nextShuffle = ev.currentTarget?.dataset.shuffle !== "1";
      try {
        const res = await apiRequest("/api/player/cd/mode", "POST", { shuffle: nextShuffle });
        if (res.usb_cd) renderUsbCdView(res.usb_cd);
        if (res.status) renderStatus(res.status);
        showToast(`🔀 CD Shuffle: ${nextShuffle ? tx("På", "On") : tx("Av", "Off")}`);
      } catch (err) {
        showToast(err.message, true);
      }
    });
    document.getElementById("cd-repeat-btn")?.addEventListener("click", async (ev) => {
      const curRep = ev.currentTarget?.dataset.repeat || "off";
      const order = ["off", "all", "one"];
      const nextRep = order[(order.indexOf(curRep) + 1) % order.length];
      try {
        const res = await apiRequest("/api/player/cd/mode", "POST", { repeat: nextRep });
        if (res.usb_cd) renderUsbCdView(res.usb_cd);
        if (res.status) renderStatus(res.status);
        const rLbl = nextRep === "one" ? tx("Gjenta spor", "Repeat track") : (nextRep === "all" ? tx("Gjenta plate", "Repeat disc") : tx("Av", "Off"));
        showToast(`🔁 CD: ${rLbl}`);
      } catch (err) {
        showToast(err.message, true);
      }
    });

    document.getElementById("cd-play-all-btn")?.addEventListener("click", playCdFromStart);
    document.getElementById("usb-cd-home-play-btn")?.addEventListener("click", playCdFromStart);
    document.getElementById("cd-rip-btn")?.addEventListener("click", startCdRip);
    document.getElementById("usb-cd-home-rip-btn")?.addEventListener("click", startCdRip);
    document.getElementById("cd-cancel-rip-btn")?.addEventListener("click", async () => {
      const res = await apiRequest("/api/player/cd/cancel-rip", "POST", {}).catch(() => null);
      if (res?.usb_cd) renderUsbCdView(res.usb_cd);
    });
    document.getElementById("cd-eject-btn")?.addEventListener("click", ejectCdTray);
    document.getElementById("cd-empty-eject-btn")?.addEventListener("click", ejectCdTray);
    document.getElementById("usb-cd-home-eject-btn")?.addEventListener("click", ejectCdTray);
    document.getElementById("cd-empty-rescan-btn")?.addEventListener("click", rescanCdDrive);
    document.getElementById("usb-cd-home-rescan-btn")?.addEventListener("click", rescanCdDrive);
    document.getElementById("usb-cd-home-open-btn")?.addEventListener("click", () => {
      switchMainView("library");
      switchLibrarySubtab("cd");
    });

    // 5B. TV Kveldsmodus, Automatisk Låthistorikk & Kunngjøring / Intercom
    document.querySelectorAll(".tv-night-dim-pill").forEach((btn) => {
      btn.addEventListener("click", () => {
        applyTvNightDimMode(btn.getAttribute("data-tv-night-dim") || "auto");
      });
    });

    const histModal = document.getElementById("track-history-modal");
    const histList = document.getElementById("track-history-list");
    const closeHistoryModal = () => {
      histModal?.classList.add("hidden");
      histModal?.classList.remove("flex");
    };
    const renderTrackHistoryRows = (items) => {
      if (!histList) return;
      clearChildren(histList);
      if (!Array.isArray(items) || items.length === 0) {
        const empty = el(
          "div",
          "rounded-2xl border border-white/10 bg-zinc-950/60 p-6 text-center text-xs font-semibold text-zinc-400",
          tx("Ingen låter er logget ennå – sett på radio, CD eller musikk, så dukker sangene automatisk opp her!", "No tracks logged yet – play radio, CD or music and songs will appear here automatically!")
        );
        histList.appendChild(empty);
        return;
      }
      const srcNames = {
        radio: "Radio",
        cd: "USB CD",
        line_in: "Vinyl-ID",
        airplay: "AirPlay",
        spotify: "Spotify",
        library: "FLAC",
        nas: "NAS",
        dab_fm: "DAB+/FM",
      };
      items.forEach((it) => {
        const row = el("div", "flex flex-wrap items-center justify-between gap-2.5 rounded-2xl border border-white/10 bg-zinc-950/70 px-3.5 py-2.5");
        const left = el("div", "min-w-0 flex-1");
        const topRow = el("div", "flex flex-wrap items-center gap-1.5");
        topRow.appendChild(el("span", "font-mono text-[10px] font-bold text-zinc-400", `${it.time_str || ""}${it.date_str ? " · " + it.date_str : ""}`));
        const badgeTxt = it.station_name || srcNames[it.source] || String(it.source || "").toUpperCase();
        if (badgeTxt) {
          topRow.appendChild(el("span", "rounded-full border border-sky-400/30 bg-sky-500/15 px-2 py-0.5 text-[10px] font-extrabold text-sky-200", badgeTxt));
        }
        left.appendChild(topRow);
        left.appendChild(el("p", "mt-0.5 truncate text-xs font-extrabold text-white", it.title || "—"));
        const subParts = [it.artist, it.album].filter(Boolean);
        if (subParts.length) {
          left.appendChild(el("p", "truncate text-[11px] font-semibold text-zinc-400", subParts.join(" • ")));
        }
        row.appendChild(left);

        const right = el("div", "flex shrink-0 items-center gap-1.5");
        const copyBtn = el("button", "rounded-xl border border-white/15 bg-white/[0.06] px-2.5 py-1.5 text-[11px] font-bold text-zinc-200 hover:bg-white/10", tx("Kopier", "Copy"));
        copyBtn.type = "button";
        copyBtn.addEventListener("click", () => {
          const txt = [it.artist, it.title].filter(Boolean).join(" – ");
          navigator.clipboard?.writeText(txt).then(
            () => showToast(tx(`Kopierte «${txt}»`, `Copied "${txt}"`)),
            () => showToast(txt)
          );
        });
        right.appendChild(copyBtn);

        if (it.station_slug) {
          const playStBtn = el("button", "rounded-xl bg-amber-500 px-2.5 py-1.5 text-[11px] font-extrabold text-zinc-950 hover:bg-amber-400", "▶ Kanal");
          playStBtn.type = "button";
          playStBtn.addEventListener("click", async () => {
            closeHistoryModal();
            try {
              const res = await apiRequest("/api/player/play", "POST", { slug: it.station_slug });
              if (res.status) renderStatus(res.status);
            } catch (err) {
              showToast(err.message, true);
            }
          });
          right.appendChild(playStBtn);
        }
        row.appendChild(right);
        histList.appendChild(row);
      });
    };
    const openHistoryModal = async () => {
      if (!histModal) return;
      histModal.classList.remove("hidden");
      histModal.classList.add("flex");
      try {
        const res = await apiRequest("/api/player/history", "GET");
        renderTrackHistoryRows(res.history || []);
      } catch (err) {
        showToast(err.message, true);
      }
    };
    document.getElementById("open-history-modal-btn")?.addEventListener("click", openHistoryModal);
    document.getElementById("track-history-close-btn")?.addEventListener("click", closeHistoryModal);
    histModal?.addEventListener("click", (ev) => {
      if (ev.target === histModal) closeHistoryModal();
    });
    document.getElementById("track-history-clear-btn")?.addEventListener("click", async () => {
      try {
        await apiRequest("/api/player/history", "DELETE", {});
        renderTrackHistoryRows([]);
        const histBadge = document.getElementById("history-count-badge");
        if (histBadge) histBadge.classList.add("hidden");
        showToast(tx("Låthistorikken er tømt.", "Track history cleared."));
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // Kunngjøring / Intercom med MediaRecorder
    const icModal = document.getElementById("intercom-modal");
    const icRecBtn = document.getElementById("intercom-rec-btn");
    const icRecStatus = document.getElementById("intercom-rec-status");
    const icVolSlider = document.getElementById("intercom-vol-slider");
    const icVolLabel = document.getElementById("intercom-vol-label");
    if (icVolSlider) {
      const savedVol = Number(localStorage.getItem("midio_intercom_vol") || "72");
      if (Number.isFinite(savedVol) && savedVol >= 40 && savedVol <= 95) {
        icVolSlider.value = String(savedVol);
        if (icVolLabel) icVolLabel.textContent = `${savedVol}%`;
      }
      icVolSlider.addEventListener("input", () => {
        const v = Math.max(40, Math.min(95, Number(icVolSlider.value) || 72));
        if (icVolLabel) icVolLabel.textContent = `${v}%`;
        try { localStorage.setItem("midio_intercom_vol", String(v)); } catch (_) {}
      });
    }
    let icRecorder = null;
    let icStream = null;
    let icChunks = [];
    let icAutoStopTimer = null;

    const stopIntercomStream = () => {
      if (icAutoStopTimer) {
        clearTimeout(icAutoStopTimer);
        icAutoStopTimer = null;
      }
      if (icStream) {
        icStream.getTracks().forEach((t) => t.stop());
        icStream = null;
      }
      icRecorder = null;
      if (icRecBtn) {
        icRecBtn.textContent = "🎙️ Start taleopptak";
        icRecBtn.className = "shrink-0 rounded-2xl border border-rose-400/45 bg-rose-500/20 px-4 py-2 text-xs font-extrabold text-rose-100 transition hover:bg-rose-500/30";
      }
    };
    const closeIntercomModal = () => {
      if (icRecorder && icRecorder.state === "recording") {
        try { icRecorder.stop(); } catch (_) {}
      }
      stopIntercomStream();
      icModal?.classList.add("hidden");
      icModal?.classList.remove("flex");
    };
    const sendIntercomPayload = async ({ message = "", preset = "chime", audio_b64 = "" }) => {
      const alsoPeers = Boolean(document.getElementById("intercom-also-peers-cb")?.checked);
      const annVol = Math.max(40, Math.min(95, Number(document.getElementById("intercom-vol-slider")?.value || "72")));
      try {
        const res = await apiRequest("/api/player/intercom", "POST", {
          message,
          preset,
          audio_b64,
          also_peers: alsoPeers,
          announce_volume: annVol,
        });
        showToast(`📢 ${res.message || tx("Kunngjøring sendt!", "Announcement sent!")}`);
      } catch (err) {
        showToast(err.message, true);
      }
    };

    document.getElementById("open-intercom-modal-btn")?.addEventListener("click", () => {
      icModal?.classList.remove("hidden");
      icModal?.classList.add("flex");
    });
    document.getElementById("intercom-close-btn")?.addEventListener("click", closeIntercomModal);
    icModal?.addEventListener("click", (ev) => {
      if (ev.target === icModal) closeIntercomModal();
    });
    document.querySelectorAll(".intercom-quick-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const preset = btn.getAttribute("data-intercom-preset") || "chime";
        const msg = btn.getAttribute("data-intercom-msg") || "";
        sendIntercomPayload({ message: msg, preset });
      });
    });
    document.getElementById("intercom-text-form")?.addEventListener("submit", (ev) => {
      ev.preventDefault();
      const inp = document.getElementById("intercom-msg-input");
      const msg = (inp?.value || "").trim();
      if (!msg) return;
      sendIntercomPayload({ message: msg, preset: "chime" });
      if (inp) inp.value = "";
    });
    icRecBtn?.addEventListener("click", async () => {
      if (icRecorder && icRecorder.state === "recording") {
        icRecorder.stop();
        return;
      }
      if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
        showToast(tx("Nettleseren støtter ikke mikrofonopptak (krever HTTPS).", "Browser does not support microphone recording (requires HTTPS)."), true);
        return;
      }
      try {
        icStream = await navigator.mediaDevices.getUserMedia({ audio: true });
        icChunks = [];
        const mime = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4"].find((m) => MediaRecorder.isTypeSupported?.(m)) || "";
        const recOpts = mime ? { mimeType: mime, audioBitsPerSecond: 32000 } : { audioBitsPerSecond: 32000 };
        icRecorder = new MediaRecorder(icStream, recOpts);
        icRecorder.ondataavailable = (ev) => {
          if (ev.data && ev.data.size > 0) icChunks.push(ev.data);
        };
        icRecorder.onstop = () => {
          const blob = new Blob(icChunks, { type: mime || "audio/webm" });
          stopIntercomStream();
          if (icRecStatus) icRecStatus.textContent = tx("Sender talemelding til høyttalere og TV...", "Sending voice announcement to speakers and TV...");
          const reader = new FileReader();
          reader.onloadend = async () => {
            const dataUrl = String(reader.result || "");
            const b64 = dataUrl.includes(",") ? dataUrl.split(",", 2)[1] : "";
            const customMsg = (document.getElementById("intercom-msg-input")?.value || "").trim();
            if (b64) {
              await sendIntercomPayload({
                message: customMsg || "🎙️ Talemelding",
                preset: "chime",
                audio_b64: b64,
              });
            }
            if (icRecStatus) icRecStatus.textContent = tx("Trykk for å ta opp stemmen din (maks 15 sek) og sende til aktive rom.", "Click to record your voice (max 15 sec) and play in active rooms.");
          };
          reader.readAsDataURL(blob);
        };
        icRecorder.start();
        icRecBtn.textContent = "⏹ Send opptak nå";
        icRecBtn.className = "shrink-0 animate-pulse rounded-2xl bg-rose-500 px-4 py-2 text-xs font-extrabold text-white shadow";
        if (icRecStatus) icRecStatus.textContent = tx("🔴 Tar opp stemme nå... Trykk «Send opptak nå» når du er ferdig.", "🔴 Recording voice... Click 'Send recording' when done.");
        icAutoStopTimer = setTimeout(() => {
          if (icRecorder && icRecorder.state === "recording") icRecorder.stop();
        }, 15000);
      } catch (err) {
        stopIntercomStream();
        showToast(tx("Fikk ikke tilgang til mikrofonen.", "Microphone permission denied."), true);
      }
    });

    // 6. RTL-SDR Offline DAB+ & FM
    document.getElementById("rtlsdr-toggle-panel-btn")?.addEventListener("click", () => {
      document.getElementById("rtlsdr-radio-panel")?.classList.toggle("hidden");
    });
    document.getElementById("rtlsdr-fm-form")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const mhz = Number(document.getElementById("rtlsdr-fm-mhz-input")?.value || "91.8");
      try {
        const res = await apiRequest("/api/player/rtlsdr/fm", "POST", { mhz });
        if (res.status) renderStatus(res.status);
      } catch (err) {
        showToast(err.message, true);
      }
    });
    document.getElementById("rtlsdr-scan-dab-btn")?.addEventListener("click", async () => {
      try {
        const res = await apiRequest("/api/player/rtlsdr/scan", "POST", {});
        if (res.rtlsdr) renderRtlSdrView(res.rtlsdr);
        showToast(tx("Skanner Band III DAB+-blokker...", "Scanning Band III DAB+ blocks..."));
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // 7. Sosial «Jukebox / Fest-kø»
    document.getElementById("jukebox-enable-cb")?.addEventListener("change", async (ev) => {
      try {
        const res = await apiRequest("/api/player/jukebox/config", "POST", { enabled: Boolean(ev.target.checked) });
        if (res.jukebox) renderJukeboxHostView(res.jukebox);
        showToast(
          ev.target.checked
            ? tx("Fest-Jukebox aktiv – QR-kode vises nå på TV-en!", "Party Jukebox active — QR code shown on TV!")
            : tx("Fest-Jukebox deaktivert.", "Party Jukebox disabled.")
        );
      } catch (err) {
        showToast(err.message, true);
      }
    });
    document.getElementById("jukebox-rotate-pin-btn")?.addEventListener("click", async () => {
      const res = await apiRequest("/api/player/jukebox/config", "POST", { rotate_pin: true }).catch(() => null);
      if (res?.jukebox) renderJukeboxHostView(res.jukebox);
    });
    document.getElementById("jukebox-next-btn")?.addEventListener("click", async () => {
      try {
        const res = await apiRequest("/api/player/queue/next", "POST", {});
        if (res.status) renderStatus(res.status);
      } catch (err) {
        showToast(err.message, true);
      }
    });
    document.getElementById("jukebox-clear-btn")?.addEventListener("click", async () => {
      const res = await apiRequest("/api/player/queue/clear", "POST", {}).catch(() => null);
      if (res?.jukebox) renderJukeboxHostView(res.jukebox);
    });

    // 8. Admin-skjemaer (NAS, Squeezelite, CD, RTL-SDR)
    document.getElementById("nas-music-config-form")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const cfg = {
        enabled: Boolean(document.getElementById("nas-enable-cb")?.checked),
        provider: document.getElementById("nas-provider-select")?.value || "subsonic",
        base_url: (document.getElementById("nas-url-input")?.value || "").trim(),
        username: (document.getElementById("nas-user-input")?.value || "").trim(),
        password: document.getElementById("nas-pass-input")?.value || "",
      };
      try {
        const res = await apiRequest("/api/admin/nas-music", "POST", { config: cfg, test_now: cfg.enabled });
        const msgEl = document.getElementById("nas-test-msg");
        if (msgEl) msgEl.textContent = res.message || tx("Lagret!", "Saved!");
        if (document.getElementById("nas-pass-input")) document.getElementById("nas-pass-input").value = "";
        showToast(res.message || tx("NAS-innstillinger lagret!", "NAS settings saved!"));
      } catch (err) {
        showToast(err.message, true);
      }
    });
    document.getElementById("squeezelite-config-form")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      try {
        await apiRequest("/api/admin/squeezelite", "POST", {
          config: {
            enabled: Boolean(document.getElementById("sq-enable-cb")?.checked),
            server_host: (document.getElementById("sq-server-input")?.value || "").trim(),
          },
        });
        showToast(tx("Squeezelite oppdatert!", "Squeezelite updated!"));
      } catch (err) {
        showToast(err.message, true);
      }
    });
    document.getElementById("cd-config-form")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      try {
        await apiRequest("/api/admin/cd", "POST", {
          config: {
            auto_action: document.getElementById("cd-auto-action-select")?.value || "ask",
            auto_eject_after_rip: Boolean(document.getElementById("cd-auto-eject-cb")?.checked),
          },
        });
        showToast(tx("CD-innstillinger lagret!", "CD settings saved!"));
      } catch (err) {
        showToast(err.message, true);
      }
    });
    document.getElementById("rtlsdr-config-form")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      try {
        await apiRequest("/api/admin/rtlsdr", "POST", {
          config: {
            auto_fallback_enabled: Boolean(document.getElementById("rtlsdr-fallback-cb")?.checked),
            fallback_mode: document.getElementById("rtlsdr-fb-mode-select")?.value || "dab",
            fallback_dab_block: (document.getElementById("rtlsdr-fb-dab-block")?.value || "12D").trim(),
            fallback_fm_mhz: Number(document.getElementById("rtlsdr-fb-fm-mhz")?.value || "91.8"),
          },
        });
        showToast(tx("DAB+/FM-beredskap lagret!", "DAB+/FM emergency config saved!"));
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // 9. Generasjon 9: Vinyl & Kassett-Studio, Levende Atmosfære (med Studio-EQ undervisning) & Følg meg i huset
    document.querySelectorAll("[data-sound-tab]").forEach((btn) => {
      btn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        switchSoundPopoverTab(btn.getAttribute("data-sound-tab") || "eq");
      });
    });

    document.getElementById("live-announcement-dismiss")?.addEventListener("click", () => {
      const wrap = document.getElementById("live-announcement-banner");
      if (wrap?.dataset.bannerId) dismissedBannerId = wrap.dataset.bannerId;
      wrap?.classList.add("hidden");
      wrap?.classList.remove("flex");
    });

    document.getElementById("vstudio-listen-btn")?.addEventListener("click", async () => {
      if (lastKnownStatus?.playing && lastKnownStatus?.source === "line_in") {
        await stopPlayback();
      } else {
        await startLineInNow();
      }
      if (lastKnownStatus?.vinyl_studio) renderVinylStudioView(lastKnownStatus.vinyl_studio);
    });
    document.getElementById("vstudio-open-lib-btn")?.addEventListener("click", () => {
      switchLibrarySubtab("local");
      loadLocalLibrary("");
    });

    document.getElementById("vstudio-start-btn")?.addEventListener("click", async () => {
      try {
        const res = await apiRequest("/api/player/vinyl-studio/start", "POST", {
          artist: (document.getElementById("vstudio-artist-input")?.value || "").trim(),
          album: (document.getElementById("vstudio-album-input")?.value || "").trim(),
          side_label: document.getElementById("vstudio-side-select")?.value || "Side A",
        });
        if (res.vinyl_studio) renderVinylStudioView(res.vinyl_studio);
        showToast(res.message || tx("Vinyl-Studio klar – senk stiften!", "Vinyl Studio ready – drop the needle!"));
      } catch (err) {
        showToast(err.message, true);
      }
    });
    document.getElementById("vstudio-stop-btn")?.addEventListener("click", async () => {
      const res = await apiRequest("/api/player/vinyl-studio/stop", "POST", {}).catch(() => null);
      if (res?.vinyl_studio) renderVinylStudioView(res.vinyl_studio);
      showToast(tx("LP-opptak lagret i FLAC-biblioteket!", "LP recording saved to FLAC library!"));
    });

    document.querySelectorAll(".ss-mode-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const mode = btn.getAttribute("data-ss-mode") || "off";
        const vol = Number(document.getElementById("ss-vol-slider")?.value || 24);
        try {
          const res = await apiRequest("/api/player/atmosphere/soundscape", "POST", { mode, volume_pct: vol });
          if (res.atmosphere) renderAtmosphereView(res.atmosphere);
          await refreshPlayerStatus(true);
        } catch (err) {
          showToast(err.message, true);
        }
      });
    });
    let ssVolT = null;
    document.getElementById("ss-vol-slider")?.addEventListener("input", (ev) => {
      const v = Number(ev.target.value || 24);
      const lbl = document.getElementById("ss-vol-label");
      if (lbl) lbl.textContent = `${v}%`;
      clearTimeout(ssVolT);
      ssVolT = setTimeout(() => {
        apiRequest("/api/player/atmosphere/soundscape", "POST", { volume_pct: v }).catch(() => null);
      }, 150);
    });
    const saveAtmosphereLightingConfig = async (showSavedToast = true) => {
      try {
        const payload = {
          wled_enabled: Boolean(document.getElementById("atm-wled-enable-cb")?.checked),
          wled_host: (document.getElementById("atm-wled-host-input")?.value || "").trim(),
          wled_led_count: Number(document.getElementById("atm-wled-leds-input")?.value || 60),
          mqtt_light_topic: (document.getElementById("atm-mqtt-topic-input")?.value || "").trim(),
          wled_bass_reactive: Boolean(document.getElementById("atm-wled-bass-cb")?.checked),
          hue_enabled: Boolean(document.getElementById("atm-hue-enable-cb")?.checked),
          hue_group_id: document.getElementById("atm-hue-group-select")?.value || "0",
          hue_brightness_pct: Number(document.getElementById("atm-hue-bri-slider")?.value || 65),
        };
        const hueIpVal = (document.getElementById("atm-hue-ip-input")?.value || "").trim();
        if (hueIpVal) payload.hue_bridge_ip = hueIpVal;
        const res = await apiRequest("/api/player/atmosphere/config", "POST", payload);
        if (res.atmosphere) renderAtmosphereView(res.atmosphere);
        if (showSavedToast) showToast(tx("Atmosfære-lys lagret!", "Atmosphere lighting saved!"));
      } catch (err) {
        showToast(err.message, true);
      }
    };

    document.getElementById("atm-save-btn")?.addEventListener("click", () => saveAtmosphereLightingConfig(true));
    document.getElementById("atm-hue-enable-cb")?.addEventListener("change", () => saveAtmosphereLightingConfig(false));
    document.getElementById("atm-hue-group-select")?.addEventListener("change", () => saveAtmosphereLightingConfig(false));
    document.getElementById("atm-wled-bass-cb")?.addEventListener("change", () => saveAtmosphereLightingConfig(false));

    let hueBriTimer = null;
    document.getElementById("atm-hue-bri-slider")?.addEventListener("input", (ev) => {
      const v = Number(ev.target.value || 65);
      const lbl = document.getElementById("atm-hue-bri-label");
      if (lbl) lbl.textContent = `${v}%`;
      clearTimeout(hueBriTimer);
      hueBriTimer = setTimeout(() => saveAtmosphereLightingConfig(false), 220);
    });

    // --- 1-trykks Stemningsvelger (#mood-popover) & Home Assistant Stemningslys ---
    const activateRoomMood = async (moodId) => {
      try {
        const res = await apiRequest("/api/player/atmosphere/mood", "POST", { mood: moodId });
        if (res.atmosphere) renderAtmosphereView(res.atmosphere);
        await refreshPlayerStatus(true);
        if (moodId === "off") {
          showToast(tx("Stemning slått av.", "Mood turned off."));
        } else {
          showToast(tx(`✨ Stemning: ${getMoodDisplayLabel(moodId)}`, `✨ Mood: ${getMoodDisplayLabel(moodId)}`));
        }
      } catch (err) {
        showToast(err.message, true);
      }
    };

    document.querySelectorAll(".mood-preset-card").forEach((card) => {
      card.addEventListener("click", () => {
        const mid = card.getAttribute("data-mood-id") || "off";
        const curMood = resolveEffectiveMoodId(latestAtmosphereState);
        activateRoomMood(curMood === mid ? "off" : mid);
      });
    });

    document.getElementById("mood-off-btn")?.addEventListener("click", () => activateRoomMood("off"));

    let moodSsTimer = null;
    document.getElementById("mood-ss-vol-slider")?.addEventListener("input", (ev) => {
      const v = Number(ev.target.value || 24);
      const lbl = document.getElementById("mood-ss-vol-label");
      if (lbl) lbl.textContent = `${v}%`;
      const otherSl = document.getElementById("ss-vol-slider");
      const otherLbl = document.getElementById("ss-vol-label");
      if (otherSl) otherSl.value = String(v);
      if (otherLbl) otherLbl.textContent = `${v}%`;
      clearTimeout(moodSsTimer);
      moodSsTimer = setTimeout(async () => {
        try {
          const res = await apiRequest("/api/player/atmosphere/soundscape", "POST", { volume_pct: v });
          if (res.atmosphere) renderAtmosphereView(res.atmosphere);
        } catch (err) {
          showToast(err.message, true);
        }
      }, 180);
    });

    let moodBriTimer = null;
    document.getElementById("mood-light-bri-slider")?.addEventListener("input", (ev) => {
      const v = Number(ev.target.value || 65);
      const lbl = document.getElementById("mood-light-bri-label");
      if (lbl) lbl.textContent = `${v}%`;
      const hueSl = document.getElementById("atm-hue-bri-slider");
      const hueLbl = document.getElementById("atm-hue-bri-label");
      if (hueSl) hueSl.value = String(v);
      if (hueLbl) hueLbl.textContent = `${v}%`;
      clearTimeout(moodBriTimer);
      moodBriTimer = setTimeout(async () => {
        try {
          const res = await apiRequest("/api/player/atmosphere/config", "POST", {
            hue_brightness_pct: v,
            ha_brightness_pct: v,
          });
          if (res.atmosphere) renderAtmosphereView(res.atmosphere);
        } catch (err) {
          showToast(err.message, true);
        }
      }, 200);
    });

    document.getElementById("mood-lights-master-cb")?.addEventListener("change", async (ev) => {
      const enableLights = Boolean(ev.target.checked);
      const payload = {};
      if (latestAtmosphereState?.ha?.paired) payload.ha_enabled = enableLights;
      if (latestAtmosphereState?.hue?.paired) payload.hue_enabled = enableLights;
      try {
        const res = await apiRequest("/api/player/atmosphere/config", "POST", payload);
        if (res.atmosphere) renderAtmosphereView(res.atmosphere);
      } catch (err) {
        showToast(err.message, true);
      }
    });

    document.querySelectorAll("[data-color-lights-mode]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const mode = btn.getAttribute("data-color-lights-mode") === "calm" ? "calm" : "pulse";
        try {
          const res = await apiRequest("/api/player/atmosphere/config", "POST", { color_lights_mode: mode });
          if (res.atmosphere) renderAtmosphereView(res.atmosphere);
          showToast(
            mode === "pulse"
              ? tx("🌈 Fargelys blinker nå i takt med musikken!", "🌈 Color lights now blink to the beat!")
              : tx("✨ Fargelys satt til rolig glød.", "✨ Color lights set to calm glow.")
          );
        } catch (err) {
          showToast(err.message, true);
        }
      });
    });

    document.querySelectorAll("[data-white-lights-mode]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const mode = btn.getAttribute("data-white-lights-mode") === "pulse" ? "pulse" : "calm";
        try {
          const res = await apiRequest("/api/player/atmosphere/config", "POST", { white_lights_mode: mode });
          if (res.atmosphere) renderAtmosphereView(res.atmosphere);
          showToast(
            mode === "pulse"
              ? tx("⚡ Hvite lys blinker nå i takt med musikken!", "⚡ White lights now blink to the beat!")
              : tx("🌙 Hvite lys satt til rolig dempet.", "🌙 White lights set to calm dimmed.")
          );
        } catch (err) {
          showToast(err.message, true);
        }
      });
    });

    document.getElementById("mood-open-lights-setup-btn")?.addEventListener("click", async () => {
      closeAllPopovers();
      if (isAdmin) {
        openModal("admin-modal");
        activateAdminTab("tab-smarthome");
        await loadAdminOverview();
        if (latestAtmosphereState) renderAtmosphereView(latestAtmosphereState);
        document.getElementById("ha-lights-admin-card")?.scrollIntoView({ behavior: "smooth", block: "center" });
      } else {
        pendingAdminTabAfterLogin = "tab-smarthome";
        pendingAdminFocusSelector = "#ha-lights-url-input";
        openModal("login-modal");
        document.getElementById("admin-pin-input")?.focus();
      }
    });

    document.getElementById("ha-lights-url-input")?.addEventListener("input", (ev) => {
      syncHaProfileSecurityLink(ev.target.value);
    });

    document.getElementById("ha-lights-autofill-btn")?.addEventListener("click", async () => {
      const btn = document.getElementById("ha-lights-autofill-btn");
      const urlInp = document.getElementById("ha-lights-url-input");
      if (!btn || !urlInp) return;
      const orig = btn.textContent;
      btn.disabled = true;
      btn.textContent = tx("⏳ Søker...", "⏳ Scanning...");
      try {
        const res = await apiRequest("/api/admin/mqtt/discover", "POST", {});
        const hit = (Array.isArray(res.devices) ? res.devices : []).find((d) => d.is_homeassistant || d.ha_web_url);
        if (hit) {
          urlInp.value = hit.ha_web_url || `http://${hit.ip}`;
          syncHaProfileSecurityLink(urlInp.value);
          showToast(tx(`Fant Home Assistant på ${urlInp.value}!`, `Found Home Assistant at ${urlInp.value}!`));
          document.getElementById("ha-lights-token-input")?.focus();
        } else {
          showToast(tx("Fant ikke Home Assistant automatisk – skriv inn IP-adressen.", "Could not find Home Assistant automatically – enter its IP."), true);
        }
      } catch (err) {
        showToast(err.message, true);
      } finally {
        btn.disabled = false;
        btn.textContent = orig;
      }
    });

    const connectOrRefreshHaLights = async (isRefreshOnly) => {
      const btn = document.getElementById(isRefreshOnly ? "ha-lights-refresh-btn" : "ha-lights-connect-btn");
      const urlVal = (document.getElementById("ha-lights-url-input")?.value || "").trim();
      const tokVal = (document.getElementById("ha-lights-token-input")?.value || "").trim();
      if (!isRefreshOnly && (!urlVal || !tokVal)) {
        showToast(tx("Fyll inn Home Assistant-adresse og tilgangsnøkkel først.", "Enter Home Assistant URL and access token first."), true);
        return;
      }
      if (btn) btn.disabled = true;
      try {
        const res = await apiRequest("/api/admin/atmosphere/ha/connect", "POST", {
          ha_url: urlVal,
          ha_token: tokVal,
          ha_enabled: true,
        });
        if (res.atmosphere) renderAtmosphereView(res.atmosphere);
        const cnt = Array.isArray(res.lights) ? res.lights.length : 0;
        showToast(tx(`Hentet ${cnt} lys fra Home Assistant!`, `Fetched ${cnt} lights from Home Assistant!`));
      } catch (err) {
        showToast(err.message, true);
      } finally {
        if (btn) btn.disabled = false;
      }
    };

    document.getElementById("ha-lights-connect-btn")?.addEventListener("click", () => connectOrRefreshHaLights(false));
    document.getElementById("ha-lights-refresh-btn")?.addEventListener("click", () => connectOrRefreshHaLights(true));

    document.getElementById("ha-lights-enable-cb")?.addEventListener("change", async (ev) => {
      try {
        const curIds = Array.isArray(latestAtmosphereState?.ha?.entity_ids) ? latestAtmosphereState.ha.entity_ids : [];
        const res = await apiRequest("/api/admin/atmosphere/ha/select", "POST", {
          ha_entity_ids: curIds,
          ha_enabled: Boolean(ev.target.checked),
        });
        if (res.atmosphere) renderAtmosphereView(res.atmosphere);
      } catch (err) {
        showToast(err.message, true);
      }
    });

    document.getElementById("ha-lights-test-btn")?.addEventListener("click", async () => {
      const btn = document.getElementById("ha-lights-test-btn");
      if (btn) btn.disabled = true;
      try {
        const res = await apiRequest("/api/admin/atmosphere/ha/test", "POST", {});
        if (res.atmosphere) renderAtmosphereView(res.atmosphere);
        showToast(tx("✨ Sendte stemningsfarger til valgte lys!", "✨ Sent mood colors to selected lights!"));
      } catch (err) {
        showToast(err.message, true);
      } finally {
        if (btn) btn.disabled = false;
      }
    });

    document.getElementById("ha-lights-unpair-btn")?.addEventListener("click", async () => {
      try {
        const res = await apiRequest("/api/admin/atmosphere/ha/unpair", "POST", {});
        if (res.atmosphere) renderAtmosphereView(res.atmosphere);
        showToast(tx("Koblet fra Home Assistant-lys.", "Disconnected Home Assistant lights."));
      } catch (err) {
        showToast(err.message, true);
      }
    });

    document.getElementById("atm-hue-discover-btn")?.addEventListener("click", async (ev) => {
      const btn = ev.currentTarget;
      const hintEl = document.getElementById("atm-hue-pair-hint");
      if (btn) btn.disabled = true;
      showProgressToast(tx("Søker etter Philips Hue Bridge på lokalnettet...", "Searching for Philips Hue Bridge on LAN..."));
      try {
        const res = await apiRequest("/api/player/atmosphere/hue/discover", "POST", {});
        if (res.atmosphere) renderAtmosphereView(res.atmosphere);
        const bridges = Array.isArray(res.bridges) ? res.bridges : [];
        if (bridges.length > 0) {
          const ipInp = document.getElementById("atm-hue-ip-input");
          if (ipInp) ipInp.value = bridges[0].ip;
          if (hintEl) {
            hintEl.textContent = tx(
              `Fant ${bridges[0].name || "Philips Hue"} (${bridges[0].ip})! Trykk én gang på den runde knappen oppå Hue-boksen, og trykk deretter «Koble til».`,
              `Found ${bridges[0].name || "Philips Hue"} (${bridges[0].ip})! Press the round link button on top of your Hue Bridge once, then tap "Connect".`
            );
            hintEl.classList.remove("hidden");
          }
          showToast(tx(`Fant Philips Hue Bridge (${bridges[0].ip})!`, `Found Philips Hue Bridge (${bridges[0].ip})!`));
        } else {
          if (hintEl) {
            hintEl.textContent = tx(
              "Fant ingen Hue Bridge automatisk – skriv inn IP-adressen til Hue Bridge (f.eks. 192.168.1.x), trykk knappen på Hue-boksen og velg «Koble til».",
              "No Hue Bridge found automatically – enter your Hue Bridge IP (e.g. 192.168.1.x), press the button on the Hue Bridge, and tap \"Connect\"."
            );
            hintEl.classList.remove("hidden");
          }
          showToast(tx("Fant ingen Hue Bridge automatisk – skriv inn IP manuelt.", "No Hue Bridge auto-discovered – enter IP manually."), true);
        }
      } catch (err) {
        showToast(err.message, true);
      } finally {
        if (btn) btn.disabled = false;
      }
    });

    document.getElementById("atm-hue-pair-btn")?.addEventListener("click", async (ev) => {
      const btn = ev.currentTarget;
      const hintEl = document.getElementById("atm-hue-pair-hint");
      const ipVal = (document.getElementById("atm-hue-ip-input")?.value || "").trim();
      if (btn) btn.disabled = true;
      try {
        const res = await apiRequest("/api/player/atmosphere/hue/pair", "POST", { bridge_ip: ipVal });
        if (res.atmosphere) renderAtmosphereView(res.atmosphere);
        if (res.paired) {
          hintEl?.classList.add("hidden");
          showToast(tx("Philips Hue tilkoblet! Velg ønsket rom i listen.", "Philips Hue connected! Pick your room from the list."));
        } else if (res.needs_button_press) {
          if (hintEl) {
            hintEl.textContent =
              res.message ||
              tx(
                "Trykk én gang på den runde knappen oppå Philips Hue-boksen, og trykk deretter «Koble til» innen 30 sekunder.",
                "Press the round button on top of your Philips Hue Bridge once, then tap \"Connect\" within 30 seconds."
              );
            hintEl.classList.remove("hidden");
          }
          showToast(tx("Trykk på den runde knappen oppå Hue-boksen og prøv igjen!", "Press the round button on top of your Hue Bridge and tap Connect!"), true);
        }
      } catch (err) {
        showToast(err.message, true);
      } finally {
        if (btn) btn.disabled = false;
      }
    });

    document.getElementById("atm-hue-refresh-groups-btn")?.addEventListener("click", async () => {
      try {
        const res = await apiRequest("/api/player/atmosphere/hue/groups", "POST", {});
        if (res.atmosphere) renderAtmosphereView(res.atmosphere);
        showToast(tx("Oppdaterte rom og soner fra Philips Hue!", "Refreshed rooms and zones from Philips Hue!"));
      } catch (err) {
        showToast(err.message, true);
      }
    });

    document.getElementById("atm-hue-test-btn")?.addEventListener("click", async () => {
      try {
        const res = await apiRequest("/api/player/atmosphere/hue/test", "POST", {});
        if (res.atmosphere) renderAtmosphereView(res.atmosphere);
        showToast(tx("Sendte atmosfærefarger til valgt Philips Hue-rom!", "Sent atmosphere colors to selected Philips Hue room!"));
      } catch (err) {
        showToast(err.message, true);
      }
    });

    document.getElementById("atm-hue-unpair-btn")?.addEventListener("click", async () => {
      try {
        const res = await apiRequest("/api/player/atmosphere/hue/unpair", "POST", {});
        if (res.atmosphere) renderAtmosphereView(res.atmosphere);
        showToast(tx("Philips Hue koblet fra.", "Philips Hue disconnected."));
      } catch (err) {
        showToast(err.message, true);
      }
    });

    const runFollowMeScan = async () => {
      const scanBtn = document.getElementById("fm-scan-btn");
      if (scanBtn) scanBtn.disabled = true;
      showToast(tx("Skanner Bluetooth-nærhet...", "Scanning nearby Bluetooth devices..."));
      try {
        const res = await apiRequest("/api/player/follow-me/scan", "POST", {});
        if (res.follow_me) renderFollowMeView(res.follow_me);
      } catch (err) {
        showToast(err.message, true);
      } finally {
        if (scanBtn) scanBtn.disabled = false;
      }
    };
    document.getElementById("fm-scan-btn")?.addEventListener("click", runFollowMeScan);
    document.getElementById("fm-clear-btn")?.addEventListener("click", async () => {
      try {
        const res = await apiRequest("/api/player/follow-me/config", "POST", {
          enabled: false,
          tracked_mac: "",
          tracked_label: "",
        });
        if (res.follow_me) renderFollowMeView(res.follow_me);
        showToast(tx("Sluttet å følge enheten.", "Stopped following device."));
      } catch (err) {
        showToast(err.message, true);
      }
    });
    const saveFollowMeToggle = async (ev) => {
      const enCb = document.getElementById("fm-enable-cb");
      const wantEnabled = Boolean(enCb?.checked);
      const hasMac = Boolean(latestFollowMeState?.config?.tracked_mac);
      if (ev?.target === enCb && wantEnabled && !hasMac) {
        enCb.checked = false;
        showToast(tx("Velg telefonen eller klokken din i listen under for å aktivere Følg meg!", "Pick your phone or watch from the list below to enable Follow Me!"));
        await runFollowMeScan();
        return;
      }
      try {
        const res = await apiRequest("/api/player/follow-me/config", "POST", {
          enabled: wantEnabled,
          mode: document.getElementById("fm-mode-select")?.value || "move",
        });
        if (res.follow_me) renderFollowMeView(res.follow_me);
      } catch (err) {
        showToast(err.message, true);
      }
    };
    document.getElementById("fm-enable-cb")?.addEventListener("change", saveFollowMeToggle);
    document.getElementById("fm-mode-select")?.addEventListener("change", saveFollowMeToggle);
  }

  // =========================================================================
  // DEDIKERT LYDBOK-MODUL (.m4b / Kapitler / Lytterprofiler / Bokmerker / NAS / CD->.m4b)
  // =========================================================================
  let cachedAudiobooksForSearch = [];
  const ALLOWED_AB_FILE_RE = /\.(m4b|m4a|mp4|mp3|opus|ogg|oga|flac|aac|wav|cue|opf|json|txt|nfo|jpg|jpeg|png|webp)$/i;
  const IGNORED_AB_FILE_RE = /^(\.ds_store|thumbs\.db|desktop\.ini|\._.*)$/i;
  const AB_SPEED_STEPS = [0.75, 0.9, 1.0, 1.15, 1.25, 1.5, 1.75, 2.0];

  const abState = {
    profileSlug: (() => {
      try {
        return window.localStorage.getItem("midio_ab_profile") || "felles";
      } catch (_e) {
        return "felles";
      }
    })(),
    playbackTarget: (() => {
      try {
        return window.localStorage.getItem("midio_ab_target") === "device" ? "device" : "home";
      } catch (_e) {
        return "home";
      }
    })(),
    offlineOnTheGo: false,
    offlineMap: new Map(), // book_uid -> offline book record
    liveDownloads: new Map(), // book_uid -> { state, percent, downloaded_bytes, total_bytes }
    profile: { id: 1, slug: "felles", display_name: "Felles", avatar_color: "#f59e0b", is_default: true },
    profiles: [],
    books: [],
    continueBooks: [],
    filter: "all",
    query: "",
    openBookUid: "",
    openBook: null,
    openBookmarks: [],
    detailTab: "chapters",
    nasFormTouched: false,
    cdRipPollTimer: null,
    uploading: false,
  };

  function isBookActiveNow(bookUid) {
    if (!bookUid || lastKnownStatus?.source !== "audiobook") return false;
    if (lastKnownStatus?.audiobook?.book_uid !== bookUid) return false;
    return Boolean(lastKnownStatus?.playing || (lastKnownStatus?.local_device_playback && lastKnownStatus?.paused));
  }

  function syncPlaybackTargetButtonsUi() {
    const effectiveTarget = abState.offlineOnTheGo ? "device" : abState.playbackTarget;
    document.querySelectorAll(".ab-target-btn").forEach((btn) => {
      const tgt = btn.getAttribute("data-ab-target") || "home";
      const active = tgt === effectiveTarget;
      const disabledHome = abState.offlineOnTheGo && tgt === "home";
      const isCompact = Boolean(btn.closest("#audiobook-detail-modal"));
      const padCls = isCompact ? "px-2.5 py-1 text-[11px]" : "px-3 py-1.5 text-xs";
      if (active) {
        btn.className =
          tgt === "device"
            ? `ab-target-btn rounded-full bg-sky-400 ${padCls} font-extrabold text-zinc-950 shadow transition`
            : `ab-target-btn rounded-full bg-amber-500 ${padCls} font-extrabold text-zinc-950 shadow transition`;
      } else if (disabledHome) {
        btn.className = `ab-target-btn rounded-full ${padCls} font-semibold text-zinc-500 opacity-50 transition`;
      } else {
        btn.className = `ab-target-btn rounded-full ${padCls} font-bold text-zinc-300 transition hover:text-white`;
      }
    });
  }

  async function refreshOfflineStorageBadges() {
    if (!window.MidioOfflineAb) return;
    try {
      const sum = await window.MidioOfflineAb.getStorageSummary();
      const devBadge = document.getElementById("ab-device-storage-badge");
      const bannerPill = document.getElementById("ab-offline-storage-pill");
      const usedTxt = formatBytesHuman(sum.used_bytes || 0);
      const booksWord = sum.ready_count === 1 ? tx("bok", "book") : tx("bøker", "books");
      if (bannerPill) {
        bannerPill.textContent = `${sum.ready_count} ${booksWord} • ${usedTxt}`;
      }
      if (devBadge) {
        if (sum.ready_count > 0 || sum.used_bytes > 0) {
          devBadge.textContent = `📱 ${sum.ready_count} ${booksWord} (${usedTxt})`;
          devBadge.classList.remove("hidden");
        } else {
          devBadge.classList.add("hidden");
        }
      }
    } catch (_e) {}
  }

  function setOfflineOnTheGo(nextOffline) {
    const isOff = Boolean(nextOffline);
    const wasOff = abState.offlineOnTheGo;
    abState.offlineOnTheGo = isOff;

    document.getElementById("ab-offline-banner")?.classList.toggle("hidden", !isOff);
    document.getElementById("ab-toggle-tools-btn")?.classList.toggle("hidden", isOff);
    document.getElementById("ab-toggle-upload-btn")?.classList.toggle("hidden", isOff);
    document.getElementById("ab-toggle-cdrip-btn")?.classList.toggle("hidden", isOff);
    document.getElementById("ab-toggle-nas-btn")?.classList.toggle("hidden", isOff);
    document.getElementById("ab-rescan-btn")?.classList.toggle("hidden", isOff);
    document.getElementById("ab-toggle-new-profile-btn")?.classList.toggle("hidden", isOff);
    if (isOff) {
      const toolsDrawer = document.getElementById("ab-tools-drawer");
      toolsDrawer?.classList.add("hidden");
      toolsDrawer?.classList.remove("flex");
      document.getElementById("ab-disk-badge")?.classList.add("hidden");
      document.getElementById("ab-upload-panel")?.classList.add("hidden");
      document.getElementById("ab-cdrip-panel")?.classList.add("hidden");
      document.getElementById("ab-nas-panel")?.classList.add("hidden");
    }
    syncPlaybackTargetButtonsUi();

    if (isOff && !wasOff) {
      if (sseSource) {
        try {
          sseSource.close();
        } catch (_e) {}
        sseSource = null;
      }
      sseHealthy = false;
      loadAudiobooksOverview(false);
      if (!initialOfflineAutoSwitched && activeMainView === "listen" && !window.location.hash) {
        initialOfflineAutoSwitched = true;
        switchMainView("audiobooks");
      }
    } else if (!isOff && wasOff) {
      if (initialOfflineAutoSwitched && activeMainView === "audiobooks" && !window.MidioOfflineAb?.isActive()) {
        initialOfflineAutoSwitched = false;
        switchMainView("listen");
      }
      connectRealtimeSSE();
      if (window.MidioOfflineAb) {
        window.MidioOfflineAb.syncPendingWithServer(abState.profileSlug).then((res) => {
          if (res && res.synced > 0) {
            showToast(tx("Synkroniserte lydbokposisjon og bokmerker til huset!", "Synced audiobook position and bookmarks to home server!"));
          }
          loadAudiobooksOverview(false);
        });
      } else {
        loadAudiobooksOverview(false);
      }
    }
  }

  async function setAudiobookPlaybackTarget(target, { triggerHandoff = true } = {}) {
    const want = target === "device" ? "device" : "home";
    if (abState.offlineOnTheGo && want === "home") {
      showToast(
        tx(
          "Ingen kontakt med hjemmeserveren akkurat nå – spiller direkte på denne enheten.",
          "Home server unreachable right now – playing directly on this device."
        )
      );
      syncPlaybackTargetButtonsUi();
      return;
    }
    abState.playbackTarget = want;
    try {
      window.localStorage.setItem("midio_ab_target", want);
    } catch (_e) {}
    syncPlaybackTargetButtonsUi();

    if (!triggerHandoff || !window.MidioOfflineAb) return;

    // 1-trykks sømløs overføring: Hjemmehøyttalere -> Denne enheten
    if (
      want === "device" &&
      !window.MidioOfflineAb.isActive() &&
      lastHomeServerStatus?.playing &&
      lastHomeServerStatus?.source === "audiobook" &&
      lastHomeServerStatus?.audiobook?.book_uid
    ) {
      const uid = lastHomeServerStatus.audiobook.book_uid;
      const pos = Math.max(0, Number(lastHomeServerStatus.media_position_sec) || 0);
      const spd = Number(lastHomeServerStatus.audiobook.playback_speed || 1.0);
      try {
        apiRequestCore("/api/player/stop", "POST", {}).catch(() => {});
        await runWithPlaybackLoading(
          tx("Flytter til enhet...", "Moving to device..."),
          `HANDOFF_DEV:${uid}`,
          () =>
            window.MidioOfflineAb.playBookLocally(uid, {
              profileSlug: abState.profileSlug,
              profileName: abState.profile?.display_name || "Felles",
              startSec: pos,
              speed: spd,
              smartRewind: false,
            }),
          "start"
        );
        showToast(tx("📱 Flyttet lydboken sømløst til denne enheten!", "📱 Seamlessly moved audiobook to this device!"));
      } catch (err) {
        showToast(err.message, true);
      }
      return;
    }

    // 1-trykks sømløs overføring: Denne enheten -> Hjemmehøyttalere
    if (want === "home" && window.MidioOfflineAb.isActive()) {
      const uid = window.MidioOfflineAb.getActiveBookUid();
      const pos = window.MidioOfflineAb.getCurrentPositionSec();
      const spd = window.MidioOfflineAb.getCurrentSpeed();
      if (!uid) return;
      try {
        await window.MidioOfflineAb.stopLocal();
        await window.MidioOfflineAb.syncPendingWithServer(abState.profileSlug);
        const res = await apiRequest("/api/player/audiobooks/play", "POST", {
          book_uid: uid,
          profile: abState.profileSlug,
          start_sec: pos,
          speed: spd,
          smart_rewind: false,
        });
        if (res?.status) {
          lastHomeServerStatus = res.status;
          renderStatus(res.status);
        }
        showToast(tx("🏠 Flyttet lydboken sømløst til hjemmehøyttalerne!", "🏠 Seamlessly moved audiobook to home speakers!"));
      } catch (err) {
        showToast(err.message, true);
      }
    }
  }

  async function startOfflineBookDownload(bookUid) {
    if (!bookUid || !window.MidioOfflineAb) return;
    if (abState.offlineOnTheGo) {
      showToast(tx("Koble til hjemmenettverket for å laste ned nye lydbøker.", "Connect to home Wi-Fi to download new audiobooks."), true);
      return;
    }
    if (window.MidioOfflineAb.isDownloading(bookUid)) {
      window.MidioOfflineAb.pauseDownload(bookUid);
      showToast(tx("Nedlasting satt på pause (kan fortsettes når som helst).", "Download paused (can resume anytime)."));
      return;
    }
    showToast(tx("⬇ Laster ned lydbok til denne enheten for frakoblet bruk...", "⬇ Downloading audiobook to this device for offline listening..."));
    try {
      await window.MidioOfflineAb.downloadBookForOffline(bookUid, abState.profileSlug);
      showToast(tx("✓ Lydboken er lagret på enheten og klar til turen!", "✓ Audiobook saved on device and ready for offline listening!"));
      await loadAudiobooksOverview(false);
      if (abState.openBookUid === bookUid) {
        openAudiobookDetailModal(bookUid);
      }
    } catch (err) {
      if (err && err.name !== "AbortError") {
        showToast(err.message || tx("Nedlasting feilet.", "Download failed."), true);
      }
    }
  }

  function mergeOfflineOverlayIntoBook(book) {
    if (!book || !book.book_uid) return book;
    const off = abState.offlineMap.get(book.book_uid);
    const liveDl = abState.liveDownloads.get(book.book_uid);
    const merged = { ...book };
    if (off) {
      merged.is_downloaded = Boolean(off.is_downloaded || off.offline_state === "ready");
      merged.offline_state = off.offline_state || off.state || "";
      merged.downloaded_bytes = Number(off.downloaded_bytes || 0);
      merged.total_bytes = Number(off.total_bytes || book.total_size_bytes || 0);
      if (abState.offlineOnTheGo && off.offline_cover_url) {
        merged.cover_url = off.offline_cover_url;
      }
      if (off.progress) {
        const srvEpoch = Number(merged.progress?.updated_epoch || 0);
        const locEpoch = Number(off.progress.updated_epoch || 0);
        if (!merged.progress || locEpoch > srvEpoch) {
          merged.progress = { ...(merged.progress || {}), ...off.progress };
        }
      }
    }
    if (liveDl) {
      merged.offline_state = liveDl.state;
      merged.is_downloaded = liveDl.state === "ready";
      if (liveDl.downloaded_bytes !== undefined) merged.downloaded_bytes = liveDl.downloaded_bytes;
      if (liveDl.total_bytes !== undefined) merged.total_bytes = liveDl.total_bytes;
      merged.offline_pct = liveDl.percent ?? 0;
    } else if (merged.total_bytes > 0 && merged.downloaded_bytes > 0) {
      merged.offline_pct = merged.is_downloaded ? 100 : Math.min(99, Math.round((merged.downloaded_bytes / merged.total_bytes) * 100));
    }
    return merged;
  }

  function abAvatarClass(hex) {
    const h = String(hex || "").toLowerCase();
    if (h.includes("10b981")) return "ab-avatar-emerald";
    if (h.includes("38bdf8")) return "ab-avatar-sky";
    if (h.includes("a855f7")) return "ab-avatar-purple";
    if (h.includes("f43f5e")) return "ab-avatar-rose";
    if (h.includes("6366f1")) return "ab-avatar-indigo";
    return "ab-avatar-amber";
  }

  function formatBookDuration(totalSec) {
    const s = Math.max(0, Math.round(Number(totalSec) || 0));
    const hrs = Math.floor(s / 3600);
    const mins = Math.floor((s % 3600) / 60);
    if (hrs > 0) {
      return window.MidioI18n && window.MidioI18n.isEn() ? `${hrs}h ${mins}m` : `${hrs}t ${mins}m`;
    }
    return `${Math.max(1, mins)}m`;
  }

  function formatAbSpeed(spd) {
    const n = Number(spd || 1);
    return `${n % 1 === 0 ? n.toFixed(1) : n}×`;
  }

  function renderListenContinueAudiobook() {
    const card = document.getElementById("listen-continue-audiobook");
    if (!card) return;
    const top = abState.continueBooks && abState.continueBooks.length ? abState.continueBooks[0] : null;
    if (!top || !top.book_uid) {
      card.classList.add("hidden");
      syncContinueMediaVisibility();
      return;
    }
    card.classList.remove("hidden");
    syncContinueMediaVisibility();
    const cov = document.getElementById("listen-ab-cover");
    if (cov) {
      cov.src = top.cover_url || "/static/icons/icon-512.png?v=7.9";
    }
    const profBadge = document.getElementById("listen-ab-profile-badge");
    if (profBadge) profBadge.textContent = abState.profile?.display_name || "Felles";
    const titleEl = document.getElementById("listen-ab-title");
    if (titleEl) titleEl.textContent = top.title || tx("Lydbok", "Audiobook");
    const pr = top.progress || {};
    const subEl = document.getElementById("listen-ab-sub");
    if (subEl) {
      const chPart = pr.chapter_title || `${tx("Kapittel", "Chapter")} ${(Number(pr.chapter_index) || 0) + 1}`;
      subEl.textContent = [top.author, chPart].filter(Boolean).join(" • ");
    }
    const progEl = document.getElementById("listen-ab-progress");
    if (progEl) progEl.value = Math.min(100, Math.max(0, Number(pr.percent) || 0));
    const timeEl = document.getElementById("listen-ab-time");
    if (timeEl) {
      const rem = Math.max(0, (Number(top.duration_sec) || 0) - (Number(pr.book_position_sec) || 0));
      timeEl.textContent = `${pr.percent || 0}% • -${formatBookDuration(rem)}`;
    }
    const resBtn = document.getElementById("listen-ab-resume-btn");
    if (resBtn) resBtn.dataset.bookUid = top.book_uid;
    const detBtn = document.getElementById("listen-ab-details-btn");
    if (detBtn) detBtn.dataset.bookUid = top.book_uid;
  }

  function renderAudiobookProfilesBar() {
    const bar = document.getElementById("ab-profiles-bar");
    if (!bar) return;
    clearChildren(bar);
    abState.profiles.forEach((p) => {
      const isCur = p.slug === abState.profile?.slug;
      const wrap = el(
        "div",
        isCur
          ? "inline-flex items-center gap-1.5 rounded-full border border-amber-400/50 bg-amber-500/20 px-3 py-1 text-xs font-extrabold text-white shadow"
          : "inline-flex items-center gap-1.5 rounded-full border border-white/10 bg-white/[0.05] px-3 py-1 text-xs font-semibold text-zinc-300 transition hover:bg-white/10 hover:text-white"
      );
      const pickBtn = el("button", "inline-flex items-center gap-1.5");
      pickBtn.type = "button";
      const dot = el("span", `inline-flex h-4 w-4 items-center justify-center rounded-full text-[9px] font-black ${abAvatarClass(p.avatar_color)}`, (p.display_name || "F").slice(0, 1).toUpperCase());
      pickBtn.appendChild(dot);
      pickBtn.appendChild(el("span", "", p.display_name));
      pickBtn.addEventListener("click", () => {
        abState.profileSlug = p.slug;
        abState.profile = p;
        try {
          window.localStorage.setItem("midio_ab_profile", p.slug);
        } catch (_e) {}
        loadAudiobooksOverview(false);
      });
      wrap.appendChild(pickBtn);

      if (isCur && !abState.offlineOnTheGo && !p.is_default && p.slug !== "felles") {
        const delBtn = el("button", "ml-0.5 rounded-full px-1 text-[11px] font-black text-zinc-400 hover:text-rose-300", "×");
        delBtn.type = "button";
        delBtn.title = tx("Slett lytterprofil", "Delete listener profile");
        delBtn.addEventListener("click", async (ev) => {
          ev.stopPropagation();
          try {
            const res = await apiRequest(`/api/player/audiobooks/profiles/${encodeURIComponent(p.id)}`, "DELETE");
            if (Array.isArray(res?.profiles)) {
              abState.profiles = res.profiles;
              try {
                window.localStorage.setItem("midio_ab_profiles_cache", JSON.stringify(abState.profiles));
              } catch (_e) {}
            }
            if (abState.profileSlug === p.slug) {
              abState.profileSlug = "felles";
              abState.profile =
                abState.profiles.find((x) => x.slug === "felles") || abState.profiles[0] || abState.profile;
              try {
                window.localStorage.setItem("midio_ab_profile", abState.profileSlug);
              } catch (_e) {}
            }
            renderAudiobookProfilesBar();
            await loadAudiobooksOverview(false);
          } catch (err) {
            showToast(err.message, true);
          }
        });
        wrap.appendChild(delBtn);
      }
      bar.appendChild(wrap);
    });
  }

  function createAudiobookCard(rawBook, compactContinue = false) {
    const book = mergeOfflineOverlayIntoBook(rawBook);
    const pr = book.progress || null;
    const isPlayingThis = isBookActiveNow(book.book_uid);
    const isDownloadingNow = Boolean(window.MidioOfflineAb?.isDownloading(book.book_uid) || book.offline_state === "downloading");
    const card = el(
      "div",
      isPlayingThis
        ? "glass-inset group relative flex cursor-pointer flex-col justify-between rounded-3xl border border-amber-400/55 bg-amber-500/[0.08] p-3.5 shadow-lg transition sm:p-4"
        : "glass-inset group relative flex cursor-pointer flex-col justify-between rounded-3xl border border-white/10 p-3.5 transition hover:border-white/25 sm:p-4"
    );
    card.addEventListener("click", () => openAudiobookDetailModal(book.book_uid));

    const topRow = el("div", "flex items-start gap-3.5");
    const cov = document.createElement("img");
    cov.src = book.cover_url || "/static/icons/icon-512.png?v=7.9";
    cov.alt = book.title || "Lydbok";
    cov.loading = "lazy";
    cov.className = compactContinue
      ? "h-20 w-20 shrink-0 rounded-2xl border border-white/15 bg-zinc-950 object-cover shadow-md"
      : "h-24 w-24 shrink-0 rounded-2xl border border-white/15 bg-zinc-950 object-cover shadow-lg";
    topRow.appendChild(cov);

    const info = el("div", "min-w-0 flex-1");
    info.appendChild(
      el(
        "h4",
        "line-clamp-2 text-sm font-black leading-snug text-white transition group-hover:text-amber-200 sm:text-base",
        book.title || tx("Lydbok", "Audiobook")
      )
    );
    if (book.author) {
      info.appendChild(el("p", "mt-0.5 truncate text-xs font-bold text-amber-300/90", book.author));
    }

    const metaParts = [formatBookDuration(book.duration_sec)];
    if ((book.chapter_count || 1) > 1) {
      metaParts.push(`${book.chapter_count} ${tx("kap.", "ch.")}`);
    }
    if (book.series) {
      metaParts.push(book.series_part ? `${book.series} #${book.series_part}` : book.series);
    }
    info.appendChild(el("p", "mt-1 truncate text-[11px] font-medium text-zinc-400", metaParts.join(" • ")));

    const statusRow = el("div", "mt-1.5 flex flex-wrap items-center gap-1.5");
    if (book.is_downloaded) {
      statusRow.appendChild(
        el(
          "span",
          "rounded-full border border-sky-400/40 bg-sky-500/15 px-2 py-0.5 text-[10px] font-bold text-sky-200",
          tx("✓ På enhet", "✓ On device")
        )
      );
    } else if (isDownloadingNow) {
      statusRow.appendChild(
        el(
          "span",
          "rounded-full border border-sky-400/45 bg-sky-500/20 px-2 py-0.5 font-mono text-[10px] font-extrabold text-sky-100",
          `⬇ ${book.offline_pct || 0}%`
        )
      );
    } else if (book.offline_state === "paused") {
      statusRow.appendChild(
        el(
          "span",
          "rounded-full border border-amber-400/35 bg-amber-500/15 px-2 py-0.5 text-[10px] font-bold text-amber-200",
          tx("⏸ Nedl. pauset", "⏸ DL paused")
        )
      );
    }
    if (pr && pr.completed) {
      statusRow.appendChild(
        el(
          "span",
          "rounded-full border border-emerald-400/35 bg-emerald-500/15 px-2 py-0.5 text-[10px] font-bold text-emerald-200",
          tx("Ferdighørt", "Completed")
        )
      );
    }
    if (statusRow.childNodes.length > 0) {
      info.appendChild(statusRow);
    }

    topRow.appendChild(info);
    card.appendChild(topRow);

    const footer = el("div", "mt-3 border-t border-white/[0.08] pt-2.5");
    if (isDownloadingNow) {
      const dlBar = document.createElement("progress");
      dlBar.className = "midio-progress mb-2.5 h-1.5 w-full";
      dlBar.max = 100;
      dlBar.value = Math.min(100, Math.max(2, Number(book.offline_pct) || 0));
      footer.appendChild(dlBar);
    } else if (pr && (pr.book_position_sec > 0 || pr.completed)) {
      const pRow = el("div", "mb-1.5 flex items-center justify-between gap-2 text-[11px]");
      const chTxt = pr.chapter_title || `${tx("Kapittel", "Chapter")} ${(Number(pr.chapter_index) || 0) + 1}`;
      pRow.appendChild(el("span", "truncate font-medium text-zinc-400", chTxt));
      const rem = Math.max(0, (Number(book.duration_sec) || 0) - (Number(pr.book_position_sec) || 0));
      pRow.appendChild(
        el(
          "span",
          "shrink-0 font-mono font-bold text-amber-300",
          pr.completed ? "100%" : `${pr.percent || 0}% • -${formatBookDuration(rem)}`
        )
      );
      footer.appendChild(pRow);
      const bar = document.createElement("progress");
      bar.className = "midio-progress mb-2.5 h-1.5 w-full";
      bar.max = 100;
      bar.value = pr.completed ? 100 : Math.min(100, Math.max(0, Number(pr.percent) || 0));
      footer.appendChild(bar);
    }

    const actions = el("div", "flex items-center justify-between gap-2");
    const playBtn = el(
      "button",
      isPlayingThis
        ? "inline-flex items-center justify-center gap-1.5 rounded-full border border-emerald-400/45 bg-emerald-500/20 px-4 py-1.5 text-xs font-black text-emerald-100"
        : "inline-flex items-center justify-center gap-1.5 rounded-full bg-gradient-to-r from-amber-400 to-amber-500 px-4 py-1.5 text-xs font-black text-zinc-950 shadow transition hover:brightness-105 active:scale-95",
      isPlayingThis
        ? (lastKnownStatus?.paused ? tx("⏸ Pauset", "⏸ Paused") : tx("Spiller nå", "Playing now"))
        : (pr && pr.book_position_sec > 5 && !pr.completed ? tx("▶ Fortsett", "▶ Resume") : tx("▶ Spill", "▶ Play"))
    );
    playBtn.type = "button";
    playBtn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      if (isPlayingThis) {
        document.getElementById("open-fullscreen-player-btn")?.click();
      } else {
        playAudiobook(book.book_uid);
      }
    });
    actions.appendChild(playBtn);

    const openHint = el(
      "span",
      "inline-flex items-center gap-1 px-2 py-1 text-xs font-bold text-zinc-400 transition group-hover:text-white",
      tx("Åpne ›", "Open ›")
    );
    actions.appendChild(openHint);

    footer.appendChild(actions);
    card.appendChild(footer);
    return card;
  }

  function renderAudiobooksShelf() {
    const contSec = document.getElementById("ab-continue-section");
    const contGrid = document.getElementById("ab-continue-grid");
    const contProfLbl = document.getElementById("ab-continue-profile-label");
    if (contSec && contGrid) {
      clearChildren(contGrid);
      const showCont = abState.filter === "all" && !abState.query && abState.continueBooks.length > 0;
      contSec.classList.toggle("hidden", !showCont);
      if (contProfLbl) contProfLbl.textContent = abState.profile?.display_name || "";
      if (showCont) {
        abState.continueBooks.slice(0, 4).forEach((b) => {
          contGrid.appendChild(createAudiobookCard(b, true));
        });
      }
    }

    const shelfGrid = document.getElementById("ab-shelf-grid");
    if (!shelfGrid) return;
    clearChildren(shelfGrid);

    const q = abState.query.trim().toLowerCase();
    const mergedBooks = abState.books.map((b) => mergeOfflineOverlayIntoBook(b));
    const filtered = mergedBooks.filter((b) => {
      const pr = b.progress || null;
      if (abState.filter === "offline" && !b.is_downloaded && b.offline_state !== "downloading" && b.offline_state !== "paused") return false;
      if (abState.filter === "progress" && (!pr || pr.completed || (Number(pr.book_position_sec) || 0) < 5)) return false;
      if (abState.filter === "local" && b.source_kind !== "local") return false;
      if (abState.filter === "nas" && b.source_kind !== "nas") return false;
      if (abState.filter === "completed" && (!pr || !pr.completed)) return false;
      if (q) {
        const hay = `${b.title || ""} ${b.author || ""} ${b.narrator || ""} ${b.description || ""} ${b.series || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    const cntBadge = document.getElementById("ab-count-badge");
    if (cntBadge) cntBadge.textContent = String(mergedBooks.length);

    if (!filtered.length) {
      let emptyMsg = mergedBooks.length
        ? tx("Ingen lydbøker samsvarer med valgt filter eller søk.", "No audiobooks match the selected filter or search.")
        : abState.scanning
          ? tx(
              "Skanner lydbokmappe og leser ut bokmetadata i bakgrunnen – bøkene dukker opp fortløpende om få øyeblikk...",
              "Scanning audiobook folder and reading book metadata in the background — books will appear momentarily..."
            )
          : tr("ab_empty_shelf");
      if (abState.offlineOnTheGo && !mergedBooks.length) {
        emptyMsg = tx(
          "Ingen lydbøker er lastet ned på denne enheten ennå. Trykk ⬇ på en lydbok mens du er hjemme på Wi-Fi for å ta den med på farten!",
          "No audiobooks downloaded on this device yet. Tap ⬇ on any audiobook while at home on Wi-Fi to take it on the go!"
        );
      } else if (abState.filter === "offline" && !filtered.length) {
        emptyMsg = tx(
          "Ingen lydbøker er lastet ned til denne enheten ennå. Trykk ⬇ på en bok i bokhyllen for å lagre den for frakoblet bruk.",
          "No audiobooks downloaded to this device yet. Tap ⬇ on any book to save it for offline listening."
        );
      }
      const emptyCard = el("div", "col-span-full flex flex-col items-center justify-center gap-3 rounded-2xl border border-white/10 bg-black/25 p-6 text-center");
      emptyCard.appendChild(el("p", "max-w-lg text-xs leading-relaxed text-zinc-400 sm:text-sm", emptyMsg));
      if (!abState.offlineOnTheGo && abState.filter === "all") {
        const upBtn = el(
          "button",
          "inline-flex items-center gap-2 rounded-full bg-gradient-to-r from-amber-400 to-amber-500 px-4 py-2 text-xs font-black text-zinc-950 shadow transition hover:brightness-105",
          tx("+ Last opp lydbok (.m4b / mappe)", "+ Upload audiobook (.m4b / folder)")
        );
        upBtn.type = "button";
        upBtn.addEventListener("click", () => {
          const drawer = document.getElementById("ab-tools-drawer");
          if (drawer?.classList.contains("hidden")) {
            document.getElementById("ab-toggle-tools-btn")?.click();
          }
          const panel = document.getElementById("ab-upload-panel");
          if (panel?.classList.contains("hidden")) {
            document.getElementById("ab-toggle-upload-btn")?.click();
          }
        });
        emptyCard.appendChild(upBtn);
      }
      shelfGrid.appendChild(emptyCard);
      return;
    }

    filtered.forEach((b) => {
      shelfGrid.appendChild(createAudiobookCard(b, false));
    });
  }

  function setAudiobookNasAuthMode(mode) {
    const clean = mode === "credentials" ? "credentials" : "anonymous";
    abState.nasAuthMode = clean;
    document.querySelectorAll(".ab-auth-mode-btn").forEach((btn) => {
      const on = btn.getAttribute("data-ab-auth") === clean;
      btn.className = on
        ? "ab-auth-mode-btn rounded-xl bg-amber-500 px-3 py-1.5 text-xs font-extrabold text-zinc-950 shadow"
        : "ab-auth-mode-btn rounded-xl px-3 py-1.5 text-xs font-bold text-zinc-300 hover:text-white";
    });
    const proto = document.getElementById("ab-nas-proto")?.value || "smb";
    document.getElementById("ab-nas-smb-creds")?.classList.toggle("hidden", proto === "nfs");
    document.getElementById("ab-nas-user-pass-row")?.classList.toggle("hidden", proto === "nfs" || clean !== "credentials");
  }

  function renderAudiobookNasSummary(nas) {
    if (!nas) return;
    const mounted = Boolean(nas.mount?.mounted);
    const authTag = nas.auth_mode === "credentials"
      ? tx("Brukernavn/passord", "Credentials")
      : tx("Anonym / Gjest", "Anonymous / Guest");
    const dot = document.getElementById("ab-nas-state-dot");
    if (dot) {
      dot.className = mounted
        ? "h-2 w-2 rounded-full bg-emerald-400 shadow-[0_0_8px_rgba(52,211,153,0.9)]"
        : "h-2 w-2 rounded-full bg-zinc-500";
    }
    const badge = document.getElementById("ab-nas-status-badge");
    if (badge) {
      badge.textContent = mounted
        ? `${tx("Tilkoblet", "Mounted")} (${(nas.protocol || "smb").toUpperCase()})`
        : tx("Ikke tilkoblet", "Not mounted");
      badge.className = mounted
        ? "shrink-0 self-start whitespace-nowrap rounded-full border border-emerald-400/40 bg-emerald-500/15 px-3 py-1 font-mono text-[11px] font-bold text-emerald-200"
        : "shrink-0 self-start whitespace-nowrap rounded-full border border-white/12 bg-white/[0.06] px-3 py-1 font-mono text-[11px] font-bold text-zinc-300";
    }
    const msg = document.getElementById("ab-nas-status-msg");
    if (msg) {
      msg.textContent = mounted && nas.host
        ? `//${nas.host}/${nas.share || ""}${nas.subdir ? "/" + nas.subdir : ""} • ${authTag}`
        : "";
    }
    const pwInp = document.getElementById("ab-nas-pass");
    if (pwInp) {
      pwInp.placeholder = nas.has_password
        ? tx("•••••••• (lagret kryptert – tomt beholder)", "•••••••• (saved encrypted — blank keeps)")
        : tx("SMB-passord (krypteres)", "SMB password (encrypted)");
    }
    if (!abState.nasFormTouched) {
      const pSel = document.getElementById("ab-nas-proto");
      const hInp = document.getElementById("ab-nas-host");
      const sInp = document.getElementById("ab-nas-share");
      const subInp = document.getElementById("ab-nas-subdir");
      const uInp = document.getElementById("ab-nas-user");
      const dInp = document.getElementById("ab-nas-domain");
      const vSel = document.getElementById("ab-nas-vers");
      if (pSel && nas.protocol) pSel.value = nas.protocol;
      if (hInp && nas.host != null) hInp.value = nas.host || "";
      if (sInp && nas.share != null) sInp.value = nas.share || "";
      if (subInp && nas.subdir != null) subInp.value = nas.subdir || "";
      if (uInp && nas.username != null) uInp.value = nas.username || "";
      if (dInp && nas.domain != null) dInp.value = nas.domain || "";
      if (vSel && nas.smb_version) vSel.value = nas.smb_version;
      setAudiobookNasAuthMode(nas.auth_mode || (nas.username ? "credentials" : "anonymous"));
    }
  }

  async function refreshOfflineMapFromIdb() {
    abState.offlineMap.clear();
    if (!window.MidioOfflineAb) return [];
    const list = await window.MidioOfflineAb.listOfflineBooks(abState.profileSlug).catch(() => []);
    list.forEach((b) => {
      if (b && b.book_uid) abState.offlineMap.set(b.book_uid, b);
    });
    await refreshOfflineStorageBadges();
    return list;
  }

  async function loadOfflineOnlyAudiobooksView() {
    const offBooks = await refreshOfflineMapFromIdb();
    const readyBooks = offBooks.filter((b) => b.is_downloaded || b.offline_state === "paused");
    if (!abState.profiles.length) {
      try {
        const cachedProfs = JSON.parse(window.localStorage.getItem("midio_ab_profiles_cache") || "[]");
        if (Array.isArray(cachedProfs) && cachedProfs.length) abState.profiles = cachedProfs;
      } catch (_e) {}
    }
    if (!abState.profiles.length) {
      abState.profiles = [abState.profile];
    }
    const foundProf = abState.profiles.find((p) => p.slug === abState.profileSlug);
    if (foundProf) abState.profile = foundProf;

    abState.books = readyBooks;
    abState.continueBooks = readyBooks
      .filter((b) => b.progress && !b.progress.completed && Number(b.progress.book_position_sec || 0) >= 5)
      .sort((a, b) => Number(b.progress?.updated_epoch || 0) - Number(a.progress?.updated_epoch || 0));
    cachedAudiobooksForSearch = abState.books;

    renderAudiobookProfilesBar();
    renderListenContinueAudiobook();
    renderAudiobooksShelf();
  }

  function updateAudiobookScanBanner(scan) {
    const wasScanning = Boolean(abState.scanning);
    const isScanning = Boolean(scan && scan.scanning);
    abState.scanning = isScanning;

    const banner = document.getElementById("ab-scan-banner");
    const txt = document.getElementById("ab-scan-banner-text");
    const pct = document.getElementById("ab-scan-banner-pct");
    if (banner) {
      banner.classList.toggle("hidden", !isScanning);
      banner.classList.toggle("flex", isScanning);
    }
    if (isScanning) {
      const total = Number(scan.total || 0);
      const proc = Number(scan.processed || 0);
      if (txt) {
        txt.textContent = total > 0
          ? tx(
              `Skanner etter lydbøker og henter bokmetadata (${proc} / ${total}) – ${abState.books.length} bøker klare...`,
              `Scanning audiobooks and extracting metadata (${proc} / ${total}) — ${abState.books.length} books ready...`
            )
          : tx(
              `Skanner lydbokmapper i bakgrunnen (${abState.books.length} bøker funnet)...`,
              `Scanning audiobook folders in background (${abState.books.length} books found)...`
            );
      }
      if (pct) {
        pct.textContent = total > 0 ? `${Math.min(99, Math.round((proc / total) * 100))}%` : "";
      }
      if (abState.scanPollTimer) clearTimeout(abState.scanPollTimer);
      abState.scanPollTimer = setTimeout(() => {
        abState.scanPollTimer = null;
        loadAudiobooksOverview(false);
      }, 2400);
    } else {
      if (abState.scanPollTimer) {
        clearTimeout(abState.scanPollTimer);
        abState.scanPollTimer = null;
      }
      if (wasScanning) {
        renderAdminMediaScan({ audiobooks: scan || { scanning: false, books_count: abState.books.length, last_scan_ts: Math.floor(Date.now() / 1000) } });
      }
    }
  }

  async function loadAudiobooksOverview(forceRescan = false) {
    syncPlaybackTargetButtonsUi();
    await refreshOfflineMapFromIdb();
    if (abState.offlineOnTheGo || (typeof navigator.onLine === "boolean" && !navigator.onLine)) {
      await loadOfflineOnlyAudiobooksView();
      return;
    }
    try {
      const res = await apiRequest(
        `/api/player/audiobooks?profile=${encodeURIComponent(abState.profileSlug)}${forceRescan ? "&rescan=1" : ""}`
      );
      if (!res || !res.ok) return;
      abState.profile = res.profile || abState.profile;
      abState.profileSlug = abState.profile.slug || "felles";
      abState.profiles = Array.isArray(res.profiles) ? res.profiles : [];
      try {
        window.localStorage.setItem("midio_ab_profiles_cache", JSON.stringify(abState.profiles));
      } catch (_e) {}

      const srvBooks = (Array.isArray(res.books) ? res.books : []).map((b) => mergeOfflineOverlayIntoBook(b));
      abState.books = srvBooks;
      abState.continueBooks = srvBooks
        .filter((b) => b.progress && !b.progress.completed && Number(b.progress.book_position_sec || 0) >= 5)
        .sort((a, b) => Number(b.progress?.updated_epoch || 0) - Number(a.progress?.updated_epoch || 0));
      cachedAudiobooksForSearch = abState.books;

      const diskBadge = document.getElementById("ab-disk-badge");
      if (diskBadge && res.disk && Number(res.disk.free_gb) > 0) {
        diskBadge.textContent = `${Number(res.disk.free_gb).toFixed(1)} GB ${tx("ledig", "free")}`;
        diskBadge.classList.remove("hidden");
      }

      updateAudiobookScanBanner(res.scan);
      renderAudiobookProfilesBar();
      renderAudiobookNasSummary(res.nas);
      renderListenContinueAudiobook();
      renderAudiobooksShelf();
    } catch (_err) {
      // Fallback til nedlastede lydbøker på enheten hvis serveren ikke svarer
      await loadOfflineOnlyAudiobooksView();
    }
  }

  async function playAudiobook(bookUid, extra = {}) {
    if (!bookUid) return;
    const playOnDevice = Boolean(abState.offlineOnTheGo || abState.playbackTarget === "device");
    if (playOnDevice && window.MidioOfflineAb) {
      try {
        const res = await runWithPlaybackLoading(
          tx("Starter lydbok...", "Starting audiobook..."),
          `LOCAL_AB:${bookUid}:${extra.chapter_index ?? ""}:${extra.start_sec ?? ""}`,
          () =>
            window.MidioOfflineAb.playBookLocally(bookUid, {
              profileSlug: abState.profileSlug,
              profileName: abState.profile?.display_name || "Felles",
              startSec: extra.start_sec ?? null,
              chapterIndex: extra.chapter_index ?? null,
              speed: extra.speed ?? null,
              smartRewind: extra.smart_rewind !== false,
            })
        );
        if (res?.status) renderStatus(res.status);
        if (Number(res?.smart_rewind_sec) > 0) {
          showToast(
            tx(
              `📱 Spiller på denne enheten (spolte ${res.smart_rewind_sec}s tilbake etter pause)`,
              `📱 Playing on this device (auto-rewound ${res.smart_rewind_sec}s after pause)`
            )
          );
        } else {
          showToast(tx("📱 Spiller lydbok på denne enheten", "📱 Playing audiobook on this device"));
        }
        loadAudiobooksOverview(false);
        if (abState.openBookUid === bookUid) {
          openAudiobookDetailModal(bookUid);
        }
      } catch (err) {
        showToast(err.message, true);
      }
      return;
    }

    try {
      if (window.MidioOfflineAb?.isActive()) {
        await window.MidioOfflineAb.stopLocal();
        await window.MidioOfflineAb.syncPendingWithServer(abState.profileSlug);
      }
      const res = await apiRequest("/api/player/audiobooks/play", "POST", {
        book_uid: bookUid,
        profile: abState.profileSlug,
        ...extra,
      });
      if (res?.status) {
        lastHomeServerStatus = res.status;
        renderStatus(res.status);
      }
      if (Number(res?.smart_rewind_sec) > 0) {
        showToast(
          tx(
            `Fortsetter lydbok (spolte automatisk ${res.smart_rewind_sec}s tilbake etter pause)`,
            `Resuming audiobook (auto-rewound ${res.smart_rewind_sec}s after pause)`
          )
        );
      } else {
        showToast(tx("Spiller lydbok", "Playing audiobook"));
      }
      loadAudiobooksOverview(false);
      if (abState.openBookUid === bookUid) {
        openAudiobookDetailModal(bookUid);
      }
    } catch (err) {
      // Hvis hjemmeserveren plutselig er utilgjengelig, men boken er lastet ned på enheten -> spill lokalt automatisk!
      const offEntry = abState.offlineMap.get(bookUid);
      if (offEntry && offEntry.is_downloaded && window.MidioOfflineAb) {
        setOfflineOnTheGo(true);
        await playAudiobook(bookUid, extra);
        return;
      }
      showToast(err.message, true);
    }
  }

  function updateAudiobookScrollMoreHint() {
    const wrap = document.getElementById("ab-scroll-more-wrap");
    const scrollBox = document.getElementById("ab-detail-scroll-box");
    const lbl = document.getElementById("ab-scroll-more-label");
    if (!wrap || !scrollBox) return;
    const modal = document.getElementById("audiobook-detail-modal");
    if (!modal || modal.classList.contains("hidden") || abState.detailTab !== "chapters") {
      wrap.classList.add("hidden");
      wrap.classList.remove("flex");
      return;
    }
    const remPx = scrollBox.scrollHeight - scrollBox.scrollTop - scrollBox.clientHeight;
    const hasMore = remPx > 28;
    const totalChaps = Array.isArray(abState.openBook?.chapters) ? abState.openBook.chapters.length : 0;
    if (lbl && totalChaps > 0) {
      lbl.textContent = tx(`Bla ned for alle ${totalChaps} kapitler`, `Scroll for all ${totalChaps} chapters`);
    }
    wrap.classList.toggle("hidden", !hasMore);
    wrap.classList.toggle("flex", hasMore);
  }

  function switchAudiobookDetailTab(tabName) {
    const clean = tabName === "about" || tabName === "bookmarks" ? tabName : "chapters";
    abState.detailTab = clean;
    document.querySelectorAll(".ab-detail-tab-btn").forEach((btn) => {
      const active = btn.getAttribute("data-ab-detail-tab") === clean;
      btn.className = active
        ? "ab-detail-tab-btn inline-flex items-center justify-center gap-1.5 rounded-full bg-white/15 px-3 py-2 text-xs font-extrabold text-white shadow transition"
        : "ab-detail-tab-btn inline-flex items-center justify-center gap-1.5 rounded-full px-3 py-2 text-xs font-bold text-zinc-300 transition hover:text-white";
    });
    document.getElementById("ab-detail-pane-chapters")?.classList.toggle("hidden", clean !== "chapters");
    document.getElementById("ab-detail-pane-about")?.classList.toggle("hidden", clean !== "about");
    document.getElementById("ab-detail-pane-bookmarks")?.classList.toggle("hidden", clean !== "bookmarks");
    window.requestAnimationFrame(updateAudiobookScrollMoreHint);
  }

  function closeAudiobookDetailDrawers() {
    document.getElementById("ab-modal-speed-panel")?.classList.add("hidden");
    document.getElementById("ab-modal-sleep-panel")?.classList.add("hidden");
    document.getElementById("ab-modal-speed-toggle-btn")?.setAttribute("aria-expanded", "false");
    document.getElementById("ab-modal-sleep-toggle-btn")?.setAttribute("aria-expanded", "false");
  }

  function renderAudiobookDetailModalContent() {
    if (!abState.openBook) return;
    const book = mergeOfflineOverlayIntoBook(abState.openBook);
    const pr = book.progress || null;
    const isPlayingThis = isBookActiveNow(book.book_uid);
    const livePos = isPlayingThis
      ? Math.max(0, Number(lastKnownStatus?.media_position_sec) || 0)
      : Math.max(0, Number(pr?.book_position_sec) || 0);
    const dur = Math.max(1, Number(book.duration_sec) || 1);
    const pct = pr?.completed && !isPlayingThis ? 100 : Math.min(100, Math.round((livePos / dur) * 100));
    const curSpd = Number((isPlayingThis ? lastKnownStatus?.audiobook?.playback_speed : pr?.playback_speed) || 1.0);
    const activeChapIdx = isPlayingThis
      ? Math.max(0, Number(lastKnownStatus?.audiobook?.chapter_index) || 0)
      : Math.max(0, Number(pr?.chapter_index) || 0);

    syncPlaybackTargetButtonsUi();

    const metaBadge = document.getElementById("ab-modal-meta-badge");
    if (metaBadge) {
      metaBadge.textContent = `${formatBookDuration(dur)} • ${book.chapter_count || 1} ${tx("kap.", "ch.")}`;
    }
    const profPill = document.getElementById("ab-modal-profile-pill");
    if (profPill) profPill.textContent = abState.profile?.display_name || "Felles";

    const cov = document.getElementById("ab-modal-cover");
    if (cov) cov.src = book.cover_url || "/static/icons/icon-512.png?v=7.9";
    const titleEl = document.getElementById("ab-modal-title");
    if (titleEl) titleEl.textContent = book.title || tx("Lydbok", "Audiobook");
    const authEl = document.getElementById("ab-modal-author");
    if (authEl) authEl.textContent = book.author || "";
    const narEl = document.getElementById("ab-modal-narrator");
    if (narEl) {
      narEl.textContent = book.narrator ? `${tx("Lest av", "Narrated by")} ${book.narrator}` : "";
    }

    const progLbl = document.getElementById("ab-modal-progress-label");
    if (progLbl) {
      if (pr?.completed && !isPlayingThis) {
        progLbl.textContent = tx("Ferdighørt (100%)", "Completed (100%)");
      } else if (livePos > 0 || isPlayingThis) {
        progLbl.textContent = `${formatCountdown(livePos)} / ${formatCountdown(dur)} (${pct}%)`;
      } else {
        progLbl.textContent = tx("Ikke påbegynt", "Not started");
      }
    }
    const remLbl = document.getElementById("ab-modal-remaining-label");
    if (remLbl) {
      const remRealSec = Math.max(0, dur - livePos) / Math.max(0.5, curSpd);
      remLbl.textContent =
        curSpd !== 1
          ? `${formatBookDuration(remRealSec)} ${tx("igjen ved", "left at")} ${formatAbSpeed(curSpd)}`
          : `${formatBookDuration(remRealSec)} ${tx("igjen", "left")}`;
    }
    const progBar = document.getElementById("ab-modal-progress");
    if (progBar) progBar.value = pct;

    const resLbl = document.getElementById("ab-modal-resume-label");
    if (resLbl) {
      resLbl.textContent = isPlayingThis
        ? tx("Åpne spiller", "Open player")
        : (livePos > 5 && !pr?.completed ? tx("Fortsett", "Resume") : tx("Spill lydbok", "Play audiobook"));
    }

    // Offline nedlastingsknapp, fremdriftslinje og slett-fra-enhet-knapp
    const dlBtn = document.getElementById("ab-modal-download-btn");
    const delOffBtn = document.getElementById("ab-modal-delete-offline-btn");
    const dlWrap = document.getElementById("ab-modal-dl-progress-wrap");
    const dlStatusTxt = document.getElementById("ab-modal-dl-status-text");
    const dlPctTxt = document.getElementById("ab-modal-dl-pct-text");
    const dlBarEl = document.getElementById("ab-modal-dl-progress");
    const isDlActive = Boolean(window.MidioOfflineAb?.isDownloading(book.book_uid) || book.offline_state === "downloading");
    const estBytes = Number(book.total_bytes || book.total_size_bytes || 0);

    if (dlBtn) {
      dlBtn.disabled = false;
      if (isDlActive) {
        dlBtn.classList.remove("hidden");
        dlBtn.className = "inline-flex h-12 shrink-0 items-center justify-center rounded-full border border-amber-400/50 bg-amber-500/20 px-4 text-xs font-extrabold text-amber-100 transition hover:bg-amber-500/30 active:scale-95";
        dlBtn.textContent = tx("⏸ Pause", "⏸ Pause");
      } else if (book.is_downloaded) {
        dlBtn.classList.remove("hidden");
        dlBtn.disabled = true;
        dlBtn.className = "inline-flex h-12 shrink-0 items-center justify-center rounded-full border border-emerald-400/40 bg-emerald-500/15 px-4 text-xs font-extrabold text-emerald-100";
        dlBtn.textContent = tx("✓ På enhet", "✓ On device");
      } else if (abState.offlineOnTheGo) {
        dlBtn.classList.add("hidden");
      } else if (book.offline_state === "paused") {
        dlBtn.classList.remove("hidden");
        dlBtn.className = "inline-flex h-12 shrink-0 items-center justify-center rounded-full border border-sky-400/45 bg-sky-500/20 px-4 text-xs font-extrabold text-sky-100 transition hover:bg-sky-500/30 active:scale-95";
        dlBtn.textContent = tx("⬇ Fortsett", "⬇ Resume");
      } else {
        dlBtn.classList.remove("hidden");
        dlBtn.className = "inline-flex h-12 shrink-0 items-center justify-center rounded-full border border-sky-400/40 bg-sky-500/15 px-4 text-xs font-extrabold text-sky-100 transition hover:bg-sky-500/25 active:scale-95";
        dlBtn.textContent = tx("⬇ Enhet", "⬇ Device");
      }
    }
    if (delOffBtn) {
      const showDel = Boolean(book.is_downloaded || book.offline_state === "paused" || book.offline_state === "error");
      delOffBtn.classList.toggle("hidden", !showDel);
    }
    if (dlWrap) {
      const showProg = Boolean(isDlActive || book.offline_state === "paused");
      dlWrap.classList.toggle("hidden", !showProg);
      if (showProg) {
        const dlPct = Math.min(100, Math.max(0, Number(book.offline_pct) || 0));
        if (dlPctTxt) dlPctTxt.textContent = `${dlPct}%`;
        if (dlBarEl) dlBarEl.value = dlPct;
        if (dlStatusTxt) {
          const dlBytesTxt = book.downloaded_bytes ? `${formatBytesHuman(book.downloaded_bytes)} / ${formatBytesHuman(estBytes || book.downloaded_bytes)}` : "";
          dlStatusTxt.textContent = isDlActive
            ? `${tx("Laster ned til enheten...", "Downloading to device...")} ${dlBytesTxt}`.trim()
            : `${tx("Nedlasting satt på pause", "Download paused")} ${dlBytesTxt ? "(" + dlBytesTxt + ")" : ""}`.trim();
        }
      }
    }

    const spdChipLbl = document.getElementById("ab-modal-speed-chip-label");
    if (spdChipLbl) spdChipLbl.textContent = formatAbSpeed(curSpd);
    const spdToggleBtn = document.getElementById("ab-modal-speed-toggle-btn");
    if (spdToggleBtn) {
      const nonDefaultSpd = Math.abs(curSpd - 1) >= 0.02;
      spdToggleBtn.className = nonDefaultSpd
        ? "inline-flex min-h-[34px] items-center gap-1 rounded-full border border-amber-400/50 bg-amber-500/20 px-3 py-1 font-mono text-xs font-black text-amber-100 transition hover:bg-amber-500/30"
        : "inline-flex min-h-[34px] items-center gap-1 rounded-full border border-white/12 bg-white/[0.06] px-3 py-1 font-mono text-xs font-black text-amber-200 transition hover:bg-white/12";
    }

    document.querySelectorAll("#ab-modal-speed-row .ab-speed-pill").forEach((btn) => {
      const s = Number(btn.getAttribute("data-ab-speed") || 1);
      const active = Math.abs(s - curSpd) < 0.02;
      btn.className = active
        ? "ab-speed-pill rounded-full bg-amber-500 px-3 py-1.5 font-mono text-xs font-black text-zinc-950 shadow"
        : "ab-speed-pill rounded-full border border-white/10 bg-white/[0.05] px-3 py-1.5 font-mono text-xs font-bold text-zinc-300 hover:text-white";
    });

    const eocOn = lastKnownStatus?.sleep_mode === "end_of_chapter";
    const sleepRemSec = Number(lastKnownStatus?.sleep_remaining_sec || 0);
    const sleepActive = Boolean(eocOn || sleepRemSec > 0);
    const sleepChipLbl = document.getElementById("ab-modal-sleep-chip-label");
    if (sleepChipLbl) {
      if (eocOn) {
        sleepChipLbl.textContent = tx("🌙 Kap.slutt", "🌙 End ch.");
      } else if (sleepRemSec > 0) {
        sleepChipLbl.textContent = `🌙 ${Math.max(1, Math.ceil(sleepRemSec / 60))}m`;
      } else {
        sleepChipLbl.textContent = tx("🌙 Sovetimer", "🌙 Sleep");
      }
    }
    const sleepToggleBtn = document.getElementById("ab-modal-sleep-toggle-btn");
    if (sleepToggleBtn) {
      sleepToggleBtn.className = sleepActive
        ? "inline-flex min-h-[34px] items-center gap-1 rounded-full border border-indigo-300/60 bg-indigo-500/25 px-3 py-1 text-xs font-extrabold text-indigo-100 transition hover:bg-indigo-500/35"
        : "inline-flex min-h-[34px] items-center gap-1 rounded-full border border-white/12 bg-white/[0.06] px-3 py-1 text-xs font-bold text-zinc-200 transition hover:bg-white/12";
    }

    const eocBtn = document.getElementById("ab-modal-sleep-eoc-btn");
    if (eocBtn) {
      eocBtn.className = eocOn
        ? "rounded-full border border-indigo-300 bg-indigo-500 px-3 py-1.5 text-xs font-extrabold text-white shadow"
        : "rounded-full border border-indigo-400/40 bg-indigo-500/15 px-3 py-1.5 text-xs font-extrabold text-indigo-200 hover:bg-indigo-500/25";
    }

    const bmCnt = document.getElementById("ab-modal-bookmarks-count");
    if (bmCnt) {
      const nBm = abState.openBookmarks.length;
      bmCnt.textContent = String(nBm);
      bmCnt.classList.toggle("hidden", nBm < 1);
    }

    const descEl = document.getElementById("ab-modal-description");
    if (descEl) {
      descEl.textContent =
        book.description ||
        tx("Ingen beskrivelse funnet i lydbokfilen ennå. Du kan legge inn beskrivelse under.", "No description embedded yet. You can add one below.");
    }
    document.getElementById("ab-modal-edit-details")?.classList.toggle("hidden", abState.offlineOnTheGo);

    const editForm = document.getElementById("ab-modal-edit-form");
    const editSig = `${book.book_uid}|${book.title || ""}|${book.author || ""}|${book.narrator || ""}|${book.description || ""}`;
    if (!editForm || editForm.dataset.editSig !== editSig) {
      if (editForm) editForm.dataset.editSig = editSig;
      const eTitle = document.getElementById("ab-edit-title");
      const eAuth = document.getElementById("ab-edit-author");
      const eNar = document.getElementById("ab-edit-narrator");
      const eDesc = document.getElementById("ab-edit-desc");
      if (eTitle) eTitle.value = book.title || "";
      if (eAuth) eAuth.value = book.author || "";
      if (eNar) eNar.value = book.narrator || "";
      if (eDesc) eDesc.value = book.description || "";
    }

    // Bokmerker (bygg kun om når listen faktisk endres, så rulling aldri avbrytes av SSE)
    const bmBox = document.getElementById("ab-modal-bookmarks-list");
    if (bmBox) {
      const bmSig = `${book.book_uid}|${abState.openBookmarks.map((b) => `${b.id}:${b.book_position_sec}:${b.note || ""}`).join(",")}`;
      if (bmBox.dataset.renderSig !== bmSig) {
        bmBox.dataset.renderSig = bmSig;
        clearChildren(bmBox);
        if (!abState.openBookmarks.length) {
          bmBox.appendChild(el("p", "py-3 text-xs text-zinc-500", tx("Ingen bokmerker lagret for denne boken ennå.", "No bookmarks saved for this book yet.")));
        } else {
          abState.openBookmarks.forEach((bm) => {
            const row = el("div", "flex items-center justify-between gap-2 rounded-xl border border-white/[0.07] bg-white/[0.04] px-2.5 py-2");
            const jumpBtn = el("button", "min-w-0 flex-1 text-left");
            jumpBtn.type = "button";
            const topLine = el("div", "flex items-center gap-1.5");
            topLine.appendChild(
              el(
                "span",
                "font-mono text-[11px] font-bold text-amber-300",
                `${bm.kind === "sleep_guard" ? "🌙 " : "🔖 "}${formatCountdown(bm.book_position_sec || 0)}`
              )
            );
            if (bm.chapter_title) {
              topLine.appendChild(el("span", "truncate text-[10px] text-zinc-400", `• ${bm.chapter_title}`));
            }
            jumpBtn.appendChild(topLine);
            if (bm.note) {
              jumpBtn.appendChild(el("p", "mt-0.5 truncate text-xs font-semibold text-zinc-100", bm.note));
            }
            jumpBtn.addEventListener("click", () => {
              playAudiobook(book.book_uid, { start_sec: Number(bm.book_position_sec) || 0, smart_rewind: false });
            });
            row.appendChild(jumpBtn);

            const isLocalBm = String(bm.id || "").startsWith("lbm_");
            if (!abState.offlineOnTheGo || isLocalBm) {
              const delBtn = el("button", "shrink-0 rounded-lg px-2 py-1 text-xs font-bold text-zinc-400 hover:bg-rose-500/20 hover:text-rose-300", "×");
              delBtn.type = "button";
              delBtn.addEventListener("click", async () => {
                try {
                  if (isLocalBm && window.MidioOfflineAb) {
                    await window.MidioOfflineAb.removeLocalBookmark(bm.id);
                  } else {
                    await apiRequest(`/api/player/audiobooks/bookmarks/${encodeURIComponent(bm.id)}?profile=${encodeURIComponent(abState.profileSlug)}`, "DELETE");
                  }
                  abState.openBookmarks = abState.openBookmarks.filter((x) => x.id !== bm.id);
                  renderAudiobookDetailModalContent();
                } catch (err) {
                  showToast(err.message, true);
                }
              });
              row.appendChild(delBtn);
            }
            bmBox.appendChild(row);
          });
        }
      }
    }

    // Kapitler (behold DOM-nodene i ro under avspilling så iPhone touch-scroll aldri avbrytes!)
    const chList = document.getElementById("ab-modal-chapters-list");
    const chCnt = document.getElementById("ab-modal-chapters-count");
    const chaps = Array.isArray(book.chapters) ? book.chapters : [];
    if (chCnt) chCnt.textContent = `${chaps.length}`;
    if (chList) {
      const hasStartedOrPlaying = livePos > 0 || isPlayingThis ? 1 : 0;
      const chapSig = `${book.book_uid}|${chaps.length}|${activeChapIdx}|${hasStartedOrPlaying}|${isPlayingThis ? 1 : 0}`;
      if (chList.dataset.renderSig !== chapSig) {
        chList.dataset.renderSig = chapSig;
        clearChildren(chList);
        chaps.forEach((ch, idx) => {
          const isCur = idx === activeChapIdx && Boolean(hasStartedOrPlaying);
          const btn = el(
            "button",
            isCur
              ? "flex w-full items-center justify-between gap-2.5 rounded-xl border border-amber-400/50 bg-amber-500/15 px-3 py-2.5 text-left transition"
              : "flex w-full items-center justify-between gap-2.5 rounded-xl border border-white/[0.06] bg-white/[0.03] px-3 py-2.5 text-left transition hover:bg-white/[0.09]"
          );
          btn.type = "button";
          const left = el("div", "flex min-w-0 items-center gap-2.5");
          left.appendChild(
            el(
              "span",
              isCur ? "font-mono text-xs font-black text-amber-300" : "font-mono text-xs font-bold text-zinc-500",
              String(idx + 1).padStart(2, "0")
            )
          );
          left.appendChild(el("span", "truncate text-xs font-bold text-white sm:text-[13px]", ch.title || `${tx("Kapittel", "Chapter")} ${idx + 1}`));
          const right = el(
            "span",
            "shrink-0 font-mono text-[11px] font-semibold text-zinc-400",
            `${formatCountdown(ch.start_sec || 0)} • ${formatBookDuration(ch.duration_sec || 60)}`
          );
          btn.appendChild(left);
          btn.appendChild(right);
          btn.addEventListener("click", () => {
            if (isPlayingThis) {
              if (window.MidioOfflineAb?.isActive()) {
                runWithPlaybackLoading(
                  tx("Bytter kapittel...", "Changing chapter..."),
                  `LOCAL_AB_CHAP:${idx}`,
                  () => window.MidioOfflineAb.stepChapterLocal({ chapter_index: idx })
                ).catch((err) => showToast(err.message, true));
              } else {
                apiRequest("/api/player/audiobooks/chapter", "POST", { chapter_index: idx })
                  .then((r) => {
                    if (r?.status) {
                      lastHomeServerStatus = r.status;
                      renderStatus(r.status);
                    }
                  })
                  .catch((err) => showToast(err.message, true));
              }
            } else {
              playAudiobook(book.book_uid, { chapter_index: idx, smart_rewind: false });
            }
          });
          chList.appendChild(btn);
        });

        // Tydelig sluttmarkør nederst så brukeren alltid vet om alle kapitler er vist
        if (chaps.length > 0) {
          const endSummary =
            chaps.length === 1
              ? tx(`1 kapittel • ${formatBookDuration(dur)} totalt`, `1 chapter • ${formatBookDuration(dur)} total`)
              : tx(`Alle ${chaps.length} kapitler vist • ${formatBookDuration(dur)} totalt`, `All ${chaps.length} chapters shown • ${formatBookDuration(dur)} total`);
          chList.appendChild(
            el(
              "p",
              "pt-2.5 text-center text-[11px] font-semibold text-zinc-500",
              `— ${endSummary} —`
            )
          );
        }
        window.requestAnimationFrame(updateAudiobookScrollMoreHint);
      }
    }
  }

  async function openAudiobookDetailModal(bookUid) {
    if (!bookUid) return;
    const modal = document.getElementById("audiobook-detail-modal");
    if (!modal) return;
    const isNewBook = abState.openBookUid !== bookUid;
    abState.openBookUid = bookUid;
    if (isNewBook) {
      switchAudiobookDetailTab("chapters");
      closeAudiobookDetailDrawers();
    }
    modal.classList.remove("hidden");
    modal.classList.add("flex");
    document.body.classList.add("overflow-hidden");
    if (isNewBook) {
      modal.querySelector(".ab-detail-scroll")?.scrollTo({ top: 0 });
    }
    window.requestAnimationFrame(updateAudiobookScrollMoreHint);
    await refreshOfflineMapFromIdb();

    if (abState.offlineOnTheGo && window.MidioOfflineAb) {
      const offDet = await window.MidioOfflineAb.getOfflineBookDetail(bookUid, abState.profileSlug);
      if (offDet && offDet.book) {
        abState.openBook = offDet.book;
        abState.openBookmarks = Array.isArray(offDet.bookmarks) ? offDet.bookmarks : [];
        renderAudiobookDetailModalContent();
      } else {
        showToast(tx("Denne lydboken er ikke lastet ned på enheten.", "This audiobook is not downloaded on this device."), true);
      }
      return;
    }

    try {
      const res = await apiRequest(`/api/player/audiobooks/${encodeURIComponent(bookUid)}?profile=${encodeURIComponent(abState.profileSlug)}`);
      if (res && res.ok && res.book) {
        abState.openBook = mergeOfflineOverlayIntoBook(res.book);
        const srvBms = Array.isArray(res.bookmarks) ? res.bookmarks : [];
        const locBms = window.MidioOfflineAb ? await window.MidioOfflineAb.listLocalBookmarks(abState.profileSlug, bookUid) : [];
        const dirtyLocBms = locBms.filter((b) => b.dirty);
        abState.openBookmarks = [...srvBms, ...dirtyLocBms].sort(
          (a, b) => (Number(a.book_position_sec) || 0) - (Number(b.book_position_sec) || 0)
        );
        if (res.profile) abState.profile = res.profile;
        renderAudiobookDetailModalContent();
      }
    } catch (err) {
      if (window.MidioOfflineAb) {
        const offDet = await window.MidioOfflineAb.getOfflineBookDetail(bookUid, abState.profileSlug);
        if (offDet && offDet.book) {
          abState.openBook = offDet.book;
          abState.openBookmarks = Array.isArray(offDet.bookmarks) ? offDet.bookmarks : [];
          renderAudiobookDetailModalContent();
          return;
        }
      }
      showToast(err.message, true);
    }
  }

  function closeAudiobookDetailModal() {
    const modal = document.getElementById("audiobook-detail-modal");
    modal?.classList.add("hidden");
    modal?.classList.remove("flex");
    const fsModal = document.getElementById("fullscreen-player-modal");
    if (!fsModal || fsModal.classList.contains("hidden")) {
      document.body.classList.remove("overflow-hidden");
    }
    closeAudiobookDetailDrawers();
    abState.openBookUid = "";
    updateAudiobookScrollMoreHint();
  }

  function syncAudiobookLiveStatus(status) {
    if (!status) return;
    const modal = document.getElementById("audiobook-detail-modal");
    if (modal && !modal.classList.contains("hidden") && abState.openBook) {
      renderAudiobookDetailModalContent();
    }
    if (status.audiobook_cd_rip) {
      renderAudiobookCdRipStatus(status.audiobook_cd_rip);
    }
  }

  function renderAudiobookCdRipStatus(rip) {
    if (!rip) return;
    const badge = document.getElementById("ab-cdrip-discs-badge");
    const finBtn = document.getElementById("ab-cdrip-finalize-btn");
    const canBtn = document.getElementById("ab-cdrip-cancel-btn");
    const wrap = document.getElementById("ab-cdrip-progress-wrap");
    const stTxt = document.getElementById("ab-cdrip-state-text");
    const pctTxt = document.getElementById("ab-cdrip-pct-text");
    const bar = document.getElementById("ab-cdrip-progress-bar");
    const discInp = document.getElementById("ab-cdrip-disc-num");

    const discsCount = Number(rip.discs_completed ?? rip.ripped_discs ?? 0);
    const stage = String(rip.stage || rip.state || "idle");
    const busy = stage === "ripping_disc" || stage === "muxing_m4b" || Boolean(rip.active);

    if (badge) {
      badge.textContent = discsCount > 0 ? `${discsCount} ${tx("plater rippet", "discs ripped")}` : tx("Klar", "Ready");
    }
    finBtn?.classList.toggle("hidden", discsCount < 1 || busy);
    canBtn?.classList.toggle("hidden", discsCount < 1 && !busy);
    wrap?.classList.toggle("hidden", stage === "idle");

    let humanMsg = stage;
    if (stage === "ripping_disc") {
      humanMsg = `${tx("Ripper plate", "Ripping disc")} ${rip.current_disc || 1} (${tx("spor", "track")} ${rip.current_track || 1}/${rip.total_tracks_on_disc || 1})...`;
    } else if (stage === "awaiting_next_disc") {
      humanMsg = `${discsCount} ${tx("plate(r) klar – sett inn neste plate eller klikk Fullfør .m4b", "disc(s) ready – insert next disc or click Finalize .m4b")}`;
    } else if (stage === "muxing_m4b") {
      humanMsg = tx("Setter sammen kapitteldelt .m4b-lydbok...", "Muxing chaptered .m4b audiobook...");
    } else if (stage === "done") {
      humanMsg = tx("Ferdig! .m4b-lydbok lagret i arkivet.", "Done! .m4b audiobook saved to archive.");
    } else if (stage === "error") {
      humanMsg = rip.error || tx("Feil under ripping", "Error during ripping");
    }
    if (stTxt) stTxt.textContent = humanMsg;
    const pct = Math.min(100, Math.max(0, Number(rip.percent ?? rip.progress_pct ?? 0)));
    if (pctTxt) pctTxt.textContent = `${pct}%`;
    if (bar) bar.value = pct;
    if (discInp && !busy && discsCount >= 1) {
      discInp.value = String(discsCount + 1);
    }
  }

  function isAllowedAudiobookRelPath(relPath, fileName) {
    const cleanName = String(fileName || "").trim();
    if (!cleanName || cleanName.startsWith(".") || IGNORED_AB_FILE_RE.test(cleanName) || !ALLOWED_AB_FILE_RE.test(cleanName)) {
      return false;
    }
    const segs = String(relPath || cleanName).replace(/\\/g, "/").split("/").filter(Boolean);
    const sysDirs = new Set(["__macosx", "@eadir", "@recycle", "#recycle", ".@__thumb", "$recycle.bin", "system volume information"]);
    for (const seg of segs) {
      const low = seg.trim().toLowerCase();
      if (!low || low.startsWith(".") || IGNORED_AB_FILE_RE.test(seg) || sysDirs.has(low)) {
        return false;
      }
    }
    return true;
  }

  async function collectAudiobookDroppedEntries(dataTransfer) {
    const out = [];
    const items = Array.from(dataTransfer?.items || []);
    const entries = items
      .map((it) => (typeof it.webkitGetAsEntry === "function" ? it.webkitGetAsEntry() : null))
      .filter(Boolean);

    if (!entries.length) {
      Array.from(dataTransfer?.files || []).forEach((file) => {
        const rel = file.webkitRelativePath || file.name;
        if (isAllowedAudiobookRelPath(rel, file.name)) out.push({ file, relPath: rel });
      });
      return out;
    }

    const walk = async (entry, prefix) => {
      if (entry.isFile) {
        await new Promise((resolve) => {
          entry.file(
            (file) => {
              const rel = prefix ? `${prefix}/${file.name}` : file.name;
              if (isAllowedAudiobookRelPath(rel, file.name)) out.push({ file, relPath: rel });
              resolve();
            },
            () => resolve()
          );
        });
      } else if (entry.isDirectory) {
        const dLow = String(entry.name || "").trim().toLowerCase();
        if (!dLow || dLow.startsWith(".") || IGNORED_AB_FILE_RE.test(entry.name) || dLow === "__macosx" || dLow === "@eadir") return;
        const nextPrefix = prefix ? `${prefix}/${entry.name}` : entry.name;
        const reader = entry.createReader();
        while (true) {
          const batch = await new Promise((resolve) => {
            reader.readEntries((r) => resolve(Array.isArray(r) ? r : []), () => resolve([]));
          });
          if (!batch.length) break;
          for (const child of batch) {
            await walk(child, nextPrefix);
          }
        }
      }
    };

    for (const e of entries) {
      await walk(e, "");
    }
    return out;
  }

  async function uploadAudiobookEntries(entries) {
    if (!entries.length || abState.uploading) return;
    const valid = entries.filter((it) => it.file && it.file.size > 0 && isAllowedAudiobookRelPath(it.relPath || it.file.name, it.file.name));
    if (!valid.length) {
      showToast(tx("Fant ingen støttede lydbokfiler i utvalget.", "No supported audiobook files found."), true);
      return;
    }

    abState.uploading = true;
    const box = document.getElementById("ab-upload-status-box");
    const txt = document.getElementById("ab-upload-status-text");
    const pctEl = document.getElementById("ab-upload-pct-text");
    const bar = document.getElementById("ab-upload-progress-bar");
    const subfolder = document.getElementById("ab-upload-subfolder")?.value?.trim() || "";
    const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute("content") || "";

    box?.classList.remove("hidden");
    const totalBytes = valid.reduce((acc, it) => acc + it.file.size, 0);
    let sentBytes = 0;
    const CHUNK_SIZE = 2 * 1024 * 1024;

    try {
      for (let fIdx = 0; fIdx < valid.length; fIdx += 1) {
        const item = valid[fIdx];
        const uploadId = `ab_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 9)}`;
        const totalSize = item.file.size;
        const totalChunks = Math.max(1, Math.ceil(totalSize / CHUNK_SIZE));

        for (let cIdx = 0; cIdx < totalChunks; cIdx += 1) {
          const offset = cIdx * CHUNK_SIZE;
          const slice = item.file.slice(offset, Math.min(totalSize, offset + CHUNK_SIZE));
          if (txt) txt.textContent = `${tx("Laster opp", "Uploading")} (${fIdx + 1}/${valid.length}): ${item.file.name}`;

          const resp = await fetch("/api/player/audiobooks/upload-chunk", {
            method: "POST",
            credentials: "same-origin",
            headers: {
              "Content-Type": "application/octet-stream",
              "X-CSRF-Token": csrfToken,
              "X-Upload-Id": uploadId,
              "X-Rel-Path": encodeURIComponent(item.relPath || item.file.name),
              "X-Subfolder": encodeURIComponent(subfolder),
              "X-Chunk-Index": String(cIdx),
              "X-Total-Chunks": String(totalChunks),
              "X-Total-Size": String(totalSize),
              "X-Offset": String(offset),
            },
            body: slice,
          });
          const data = await resp.json().catch(() => ({}));
          if (!resp.ok || data.ok === false) {
            throw new Error(data.error || tx("Opplasting av lydbok feilet.", "Audiobook upload failed."));
          }
          sentBytes += slice.size;
          const pct = Math.min(100, Math.round((sentBytes / Math.max(1, totalBytes)) * 100));
          if (pctEl) pctEl.textContent = `${pct}%`;
          if (bar) bar.value = pct;
        }
      }

      if (txt) txt.textContent = tx("Indekserer kapitler og omslag...", "Indexing chapters and cover art...");
      await apiRequest("/api/player/audiobooks/upload-complete", "POST", {});
      showToast(tx("Lydbok lastet opp og indeksert!", "Audiobook uploaded and indexed!"));
      await loadAudiobooksOverview(true);
    } catch (err) {
      showToast(err.message || tx("Feil ved opplasting", "Upload error"), true);
    } finally {
      abState.uploading = false;
      setTimeout(() => box?.classList.add("hidden"), 2400);
    }
  }

  function bindAudiobookControls() {
    // «Lytt nå» hurtigkort for påbegynt lydbok
    document.getElementById("listen-ab-resume-btn")?.addEventListener("click", (ev) => {
      const uid = ev.currentTarget?.dataset.bookUid || "";
      if (uid) playAudiobook(uid);
    });
    document.getElementById("listen-ab-details-btn")?.addEventListener("click", (ev) => {
      const uid = ev.currentTarget?.dataset.bookUid || "";
      if (uid) openAudiobookDetailModal(uid);
    });

    // Tilbake til hovedsiden («Lytt nå») fra lydbokbiblioteket
    document.getElementById("ab-back-home-btn")?.addEventListener("click", () => {
      switchMainView("listen");
      window.scrollTo({ top: 0, behavior: "smooth" });
    });

    // Samlet Verktøy-skuff + underpaneler i Lydbok-fanen
    document.getElementById("ab-toggle-tools-btn")?.addEventListener("click", (ev) => {
      const drawer = document.getElementById("ab-tools-drawer");
      if (!drawer) return;
      const willOpen = drawer.classList.contains("hidden");
      drawer.classList.toggle("hidden", !willOpen);
      drawer.classList.toggle("flex", willOpen);
      ev.currentTarget?.setAttribute("aria-expanded", willOpen ? "true" : "false");
      if (!willOpen) {
        document.getElementById("ab-upload-panel")?.classList.add("hidden");
        document.getElementById("ab-cdrip-panel")?.classList.add("hidden");
      }
    });

    document.getElementById("ab-toggle-upload-btn")?.addEventListener("click", () => {
      document.getElementById("ab-cdrip-panel")?.classList.add("hidden");
      document.getElementById("ab-upload-panel")?.classList.toggle("hidden");
    });
    document.getElementById("ab-toggle-cdrip-btn")?.addEventListener("click", async () => {
      const p = document.getElementById("ab-cdrip-panel");
      if (!p) return;
      document.getElementById("ab-upload-panel")?.classList.add("hidden");
      const willShow = p.classList.contains("hidden");
      p.classList.toggle("hidden", !willShow);
      if (willShow) {
        try {
          const r = await apiRequest("/api/player/audiobooks/cd-rip/status");
          if (r?.cd_rip) renderAudiobookCdRipStatus(r.cd_rip);
        } catch (_e) {}
      }
    });
    document.getElementById("ab-rescan-btn")?.addEventListener("click", async () => {
      showToast(tx("Skanner lydbokarkiv...", "Scanning audiobook archive..."));
      await loadAudiobooksOverview(true);
    });

    // Ny lytterprofil («Hvem lytter?»)
    document.getElementById("ab-toggle-new-profile-btn")?.addEventListener("click", () => {
      const f = document.getElementById("ab-new-profile-form");
      if (!f) return;
      const show = f.classList.contains("hidden");
      f.classList.toggle("hidden", !show);
      f.classList.toggle("flex", show);
      if (show) document.getElementById("ab-new-profile-name")?.focus();
    });
    document.getElementById("ab-new-profile-form")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const formEl = ev.currentTarget;
      const inp = document.getElementById("ab-new-profile-name");
      const col = document.getElementById("ab-new-profile-color");
      const name = inp?.value?.trim() || "";
      if (!name) return;
      try {
        const res = await apiRequest("/api/player/audiobooks/profiles", "POST", {
          display_name: name,
          avatar_color: col?.value || "#f59e0b",
        });
        if (inp) inp.value = "";
        formEl?.classList.add("hidden");
        formEl?.classList.remove("flex");
        if (res?.profile?.slug) {
          abState.profile = res.profile;
          abState.profileSlug = res.profile.slug;
          try {
            window.localStorage.setItem("midio_ab_profile", res.profile.slug);
          } catch (_e) {}
        }
        if (Array.isArray(res?.profiles)) {
          abState.profiles = res.profiles;
          try {
            window.localStorage.setItem("midio_ab_profiles_cache", JSON.stringify(abState.profiles));
          } catch (_e) {}
        } else if (res?.profile && !abState.profiles.some((p) => p.slug === res.profile.slug)) {
          abState.profiles = [...abState.profiles, res.profile];
        }
        renderAudiobookProfilesBar();
        renderListenContinueAudiobook();
        await loadAudiobooksOverview(false);
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // Filter og søk
    document.querySelectorAll(".ab-filter-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        abState.filter = btn.getAttribute("data-ab-filter") || "all";
        document.querySelectorAll(".ab-filter-btn").forEach((b) => {
          const on = b === btn;
          b.className = on
            ? "ab-filter-btn rounded-full bg-white/15 px-3.5 py-1.5 text-xs font-extrabold text-white shadow"
            : "ab-filter-btn rounded-full px-3.5 py-1.5 text-xs font-bold text-zinc-300 hover:text-white";
        });
        renderAudiobooksShelf();
      });
    });
    document.getElementById("ab-search-input")?.addEventListener("input", (ev) => {
      abState.query = ev.target.value || "";
      renderAudiobooksShelf();
    });

    // Opplasting: filer, bokmappe & drag-and-drop
    const abFilesInp = document.getElementById("ab-upload-files-input");
    const abFolderInp = document.getElementById("ab-upload-folder-input");
    const abDrop = document.getElementById("ab-upload-dropzone");
    abFilesInp?.addEventListener("change", () => {
      const picked = Array.from(abFilesInp.files || []).map((f) => ({ file: f, relPath: f.webkitRelativePath || f.name }));
      abFilesInp.value = "";
      if (picked.length) uploadAudiobookEntries(picked);
    });
    abFolderInp?.addEventListener("change", () => {
      const picked = Array.from(abFolderInp.files || []).map((f) => ({ file: f, relPath: f.webkitRelativePath || f.name }));
      abFolderInp.value = "";
      if (picked.length) uploadAudiobookEntries(picked);
    });
    if (abDrop) {
      let depth = 0;
      abDrop.addEventListener("dragenter", (ev) => {
        ev.preventDefault();
        depth += 1;
        abDrop.classList.add("bg-amber-500/10");
      });
      abDrop.addEventListener("dragover", (ev) => {
        ev.preventDefault();
      });
      abDrop.addEventListener("dragleave", (ev) => {
        ev.preventDefault();
        depth = Math.max(0, depth - 1);
        if (depth === 0) abDrop.classList.remove("bg-amber-500/10");
      });
      abDrop.addEventListener("drop", async (ev) => {
        ev.preventDefault();
        depth = 0;
        abDrop.classList.remove("bg-amber-500/10");
        const items = await collectAudiobookDroppedEntries(ev.dataTransfer);
        if (items.length) uploadAudiobookEntries(items);
      });
    }

    // Flerplate Lydbok-CD -> .m4b-ripper
    const pollCdRipWhileActive = () => {
      if (abState.cdRipPollTimer) clearInterval(abState.cdRipPollTimer);
      abState.cdRipPollTimer = setInterval(async () => {
        try {
          const r = await apiRequest("/api/player/audiobooks/cd-rip/status");
          if (r?.cd_rip) {
            renderAudiobookCdRipStatus(r.cd_rip);
            const st = String(r.cd_rip.stage || r.cd_rip.state || "idle");
            if (st !== "ripping_disc" && st !== "muxing_m4b" && !r.cd_rip.active) {
              clearInterval(abState.cdRipPollTimer);
              abState.cdRipPollTimer = null;
              if (st === "done") loadAudiobooksOverview(true);
            }
          }
        } catch (_e) {}
      }, 1200);
    };
    document.getElementById("ab-cdrip-start-btn")?.addEventListener("click", async () => {
      const title = document.getElementById("ab-cdrip-title")?.value?.trim() || "";
      if (!title) {
        showToast(tx("Skriv inn boktittel før du starter ripping.", "Enter book title before ripping."), true);
        return;
      }
      try {
        const res = await apiRequest("/api/player/audiobooks/cd-rip/start-disc", "POST", {
          title,
          author: document.getElementById("ab-cdrip-author")?.value?.trim() || "",
          narrator: document.getElementById("ab-cdrip-narrator")?.value?.trim() || "",
          description: document.getElementById("ab-cdrip-desc")?.value?.trim() || "",
          disc_number: Number(document.getElementById("ab-cdrip-disc-num")?.value || 1),
        });
        if (res?.cd_rip) renderAudiobookCdRipStatus(res.cd_rip);
        showToast(tx("Ripper lydbok-CD i bakgrunnen...", "Ripping audiobook CD in background..."));
        pollCdRipWhileActive();
      } catch (err) {
        showToast(err.message, true);
      }
    });
    document.getElementById("ab-cdrip-finalize-btn")?.addEventListener("click", async () => {
      try {
        showToast(tx("Setter sammen alle plater til én kapitteldelt .m4b...", "Muxing all discs into one chaptered .m4b..."));
        pollCdRipWhileActive();
        const res = await apiRequest("/api/player/audiobooks/cd-rip/finalize", "POST", {
          title: document.getElementById("ab-cdrip-title")?.value?.trim() || "",
          author: document.getElementById("ab-cdrip-author")?.value?.trim() || "",
          narrator: document.getElementById("ab-cdrip-narrator")?.value?.trim() || "",
          description: document.getElementById("ab-cdrip-desc")?.value?.trim() || "",
        });
        if (res?.cd_rip) renderAudiobookCdRipStatus(res.cd_rip);
        showToast(tx("Ferdig! .m4b-lydboken ligger nå i bokhyllen.", "Done! The .m4b audiobook is now on your bookshelf."));
        await loadAudiobooksOverview(true);
      } catch (err) {
        showToast(err.message, true);
      }
    });
    document.getElementById("ab-cdrip-cancel-btn")?.addEventListener("click", async () => {
      try {
        const res = await apiRequest("/api/player/audiobooks/cd-rip/cancel", "POST", {});
        if (res?.cd_rip) renderAudiobookCdRipStatus(res.cd_rip);
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // NAS SMB/NFS-skjema for lydbøker (støtter både Anonym/Gjest og Brukernavn/Passord)
    document.querySelectorAll(".ab-auth-mode-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        abState.nasFormTouched = true;
        setAudiobookNasAuthMode(btn.getAttribute("data-ab-auth") || "anonymous");
      });
    });
    document.getElementById("ab-nas-proto")?.addEventListener("change", () => {
      abState.nasFormTouched = true;
      setAudiobookNasAuthMode(abState.nasAuthMode || "anonymous");
    });
    document.getElementById("ab-nas-host")?.addEventListener("blur", () => {
      autoSplitSmbUncInputs(
        document.getElementById("ab-nas-host"),
        document.getElementById("ab-nas-share"),
        document.getElementById("ab-nas-subdir")
      );
    });
    document.getElementById("ab-nas-form")?.addEventListener("input", () => {
      abState.nasFormTouched = true;
    });
    document.getElementById("ab-nas-form")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      autoSplitSmbUncInputs(
        document.getElementById("ab-nas-host"),
        document.getElementById("ab-nas-share"),
        document.getElementById("ab-nas-subdir")
      );
      const authMode = abState.nasAuthMode === "credentials" ? "credentials" : "anonymous";
      try {
        showToast(tx("Kobler til SMB/NAS-lydbokmappe...", "Mounting Audiobook SMB/NAS share..."));
        const res = await apiRequest("/api/admin/audiobooks/nas", "POST", {
          enabled: true,
          protocol: document.getElementById("ab-nas-proto")?.value || "smb",
          auth_mode: authMode,
          host: document.getElementById("ab-nas-host")?.value?.trim() || "",
          share: document.getElementById("ab-nas-share")?.value?.trim() || "",
          subdir: document.getElementById("ab-nas-subdir")?.value?.trim() || "",
          username: authMode === "credentials" ? (document.getElementById("ab-nas-user")?.value?.trim() || "") : "",
          password: authMode === "credentials" ? (document.getElementById("ab-nas-pass")?.value || "") : "",
          domain: authMode === "credentials" ? (document.getElementById("ab-nas-domain")?.value?.trim() || "") : "",
          smb_version: document.getElementById("ab-nas-vers")?.value || "auto",
        });
        const pwInp = document.getElementById("ab-nas-pass");
        if (pwInp) pwInp.value = "";
        abState.nasFormTouched = false;
        renderAudiobookNasSummary({ ...(res.nas || {}), mount: res.mount });
        renderAdminMediaScan({ audiobooks: { scanning: true } });
        showToast(tx("SMB/NAS-lydbokmappe tilkoblet! Indekserer bøker i bakgrunnen...", "Audiobook SMB/NAS mounted! Indexing books in background..."));
        await loadAudiobooksOverview(false);
      } catch (err) {
        showToast(err.message, true);
      }
    });
    document.getElementById("ab-nas-unmount-btn")?.addEventListener("click", async () => {
      try {
        const res = await apiRequest("/api/admin/audiobooks/nas", "POST", {
          enabled: false,
          protocol: document.getElementById("ab-nas-proto")?.value || "smb",
          auth_mode: abState.nasAuthMode || "anonymous",
          host: document.getElementById("ab-nas-host")?.value?.trim() || "",
          share: document.getElementById("ab-nas-share")?.value?.trim() || "",
          subdir: document.getElementById("ab-nas-subdir")?.value?.trim() || "",
        });
        abState.nasFormTouched = false;
        renderAudiobookNasSummary({ ...(res.nas || {}), mount: { mounted: false } });
        showToast(tx("SMB/NAS-lydbokmappe koblet fra.", "Audiobook SMB/NAS unmounted."));
        await loadAudiobooksOverview(true);
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // Bokdetalj-modal kontroller (Lukk, Tilbake til Lydbøker, Tilbake til Hovedside, Faner & Skuffer)
    const abModal = document.getElementById("audiobook-detail-modal");
    const dismissFullscreenIfOpen = () => {
      const fsModal = document.getElementById("fullscreen-player-modal");
      if (fsModal && !fsModal.classList.contains("hidden")) {
        document.getElementById("close-fullscreen-player-btn")?.click();
      }
    };
    document.getElementById("ab-modal-close-btn")?.addEventListener("click", closeAudiobookDetailModal);
    document.getElementById("ab-modal-back-btn")?.addEventListener("click", () => {
      closeAudiobookDetailModal();
      dismissFullscreenIfOpen();
      if (activeMainView !== "audiobooks") {
        switchMainView("audiobooks");
      }
    });
    document.getElementById("ab-modal-home-btn")?.addEventListener("click", () => {
      closeAudiobookDetailModal();
      dismissFullscreenIfOpen();
      switchMainView("listen");
      window.scrollTo({ top: 0, behavior: "smooth" });
    });
    abModal?.addEventListener("click", (ev) => {
      if (ev.target === abModal) closeAudiobookDetailModal();
    });
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape" && abModal && !abModal.classList.contains("hidden")) {
        closeAudiobookDetailModal();
      }
    });

    // Sammenslåbare skuffer for Hastighet og Sovetimer inne i boken
    document.getElementById("ab-modal-speed-toggle-btn")?.addEventListener("click", (ev) => {
      const spdPanel = document.getElementById("ab-modal-speed-panel");
      const slpPanel = document.getElementById("ab-modal-sleep-panel");
      if (!spdPanel) return;
      const willOpen = spdPanel.classList.contains("hidden");
      slpPanel?.classList.add("hidden");
      document.getElementById("ab-modal-sleep-toggle-btn")?.setAttribute("aria-expanded", "false");
      spdPanel.classList.toggle("hidden", !willOpen);
      ev.currentTarget?.setAttribute("aria-expanded", willOpen ? "true" : "false");
    });
    document.getElementById("ab-modal-sleep-toggle-btn")?.addEventListener("click", (ev) => {
      const slpPanel = document.getElementById("ab-modal-sleep-panel");
      const spdPanel = document.getElementById("ab-modal-speed-panel");
      if (!slpPanel) return;
      const willOpen = slpPanel.classList.contains("hidden");
      spdPanel?.classList.add("hidden");
      document.getElementById("ab-modal-speed-toggle-btn")?.setAttribute("aria-expanded", "false");
      slpPanel.classList.toggle("hidden", !willOpen);
      ev.currentTarget?.setAttribute("aria-expanded", willOpen ? "true" : "false");
    });

    // Fanevelger i bokdetaljer: Kapitler | Om boken | Bokmerker
    document.querySelectorAll(".ab-detail-tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        switchAudiobookDetailTab(btn.getAttribute("data-ab-detail-tab") || "chapters");
      });
    });

    // Rulle-deteksjon for «Bla ned for alle X kapitler»-indikatoren
    const abScrollBox = document.getElementById("ab-detail-scroll-box");
    abScrollBox?.addEventListener("scroll", updateAudiobookScrollMoreHint, { passive: true });
    window.addEventListener("resize", updateAudiobookScrollMoreHint, { passive: true });
    document.getElementById("ab-scroll-more-btn")?.addEventListener("click", () => {
      if (!abScrollBox) return;
      abScrollBox.scrollBy({ top: Math.max(220, Math.round(abScrollBox.clientHeight * 0.65)), behavior: "smooth" });
    });
    document.getElementById("ab-modal-resume-btn")?.addEventListener("click", () => {
      if (!abState.openBookUid) return;
      if (isBookActiveNow(abState.openBookUid)) {
        closeAudiobookDetailModal();
        document.getElementById("open-fullscreen-player-btn")?.click();
      } else {
        playAudiobook(abState.openBookUid);
      }
    });
    document.getElementById("ab-modal-restart-btn")?.addEventListener("click", () => {
      if (abState.openBookUid) playAudiobook(abState.openBookUid, { start_sec: 0, smart_rewind: false });
    });
    document.getElementById("ab-modal-complete-btn")?.addEventListener("click", async () => {
      if (!abState.openBookUid) return;
      if (abState.offlineOnTheGo && window.MidioOfflineAb && abState.openBook) {
        await window.MidioOfflineAb.saveLocalProgress(abState.profileSlug, abState.openBook, {
          book_position_sec: Number(abState.openBook.duration_sec || 0),
          completed: true,
          mark_paused: true,
          dirty: true,
        });
        showToast(tx("Markert som ferdighørt (synkroniseres automatisk hjemme).", "Marked as completed (syncs automatically at home)."));
        await openAudiobookDetailModal(abState.openBookUid);
        loadAudiobooksOverview(false);
        return;
      }
      try {
        await apiRequest("/api/player/audiobooks/mark-state", "POST", {
          book_uid: abState.openBookUid,
          profile: abState.profileSlug,
          action: "complete",
        });
        showToast(tx("Markert som ferdighørt.", "Marked as completed."));
        await openAudiobookDetailModal(abState.openBookUid);
        loadAudiobooksOverview(false);
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // Offline-nedlasting, sletting fra enheten og 1-trykks avspillingsmål (Hjemmehøyttalere <-> Denne enheten)
    document.querySelectorAll(".ab-target-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const tgt = btn.getAttribute("data-ab-target") || "home";
        setAudiobookPlaybackTarget(tgt, { triggerHandoff: true });
      });
    });
    document.getElementById("ab-modal-download-btn")?.addEventListener("click", () => {
      if (abState.openBookUid) startOfflineBookDownload(abState.openBookUid);
    });
    document.getElementById("ab-modal-delete-offline-btn")?.addEventListener("click", async () => {
      if (!abState.openBookUid || !window.MidioOfflineAb) return;
      await window.MidioOfflineAb.deleteOfflineBook(abState.openBookUid);
      abState.liveDownloads.delete(abState.openBookUid);
      await refreshOfflineMapFromIdb();
      if (abState.openBook) {
        abState.openBook.is_downloaded = false;
        abState.openBook.offline_state = "";
        abState.openBook.downloaded_bytes = 0;
        renderAudiobookDetailModalContent();
      }
      renderAudiobooksShelf();
      showToast(
        tx(
          "Fjernet nedlastet lydfil fra enheten (lytteposisjon og bokmerker er beholdt).",
          "Removed downloaded audio from device (listening position and bookmarks kept)."
        )
      );
    });

    document.querySelectorAll("#ab-modal-speed-row .ab-speed-pill").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const spd = Number(btn.getAttribute("data-ab-speed") || 1);
        closeAudiobookDetailDrawers();
        const activeLocalForOpenBook = Boolean(
          window.MidioOfflineAb?.isActive() && window.MidioOfflineAb.getActiveBookUid() === abState.openBookUid
        );
        if (activeLocalForOpenBook) {
          await window.MidioOfflineAb.setSpeedLocal(spd);
          if (abState.openBook) {
            abState.openBook.progress = { ...(abState.openBook.progress || {}), playback_speed: spd };
            renderAudiobookDetailModalContent();
          }
          showToast(`${tx("Hastighet:", "Speed:")} ${formatAbSpeed(spd)}`);
          return;
        }
        if (abState.offlineOnTheGo && window.MidioOfflineAb && abState.openBook) {
          await window.MidioOfflineAb.saveLocalProgress(abState.profileSlug, abState.openBook, {
            playback_speed: spd,
            dirty: true,
          });
          abState.openBook.progress = { ...(abState.openBook.progress || {}), playback_speed: spd };
          renderAudiobookDetailModalContent();
          showToast(`${tx("Hastighet:", "Speed:")} ${formatAbSpeed(spd)}`);
          return;
        }
        try {
          const res = await apiRequest("/api/player/audiobooks/speed", "POST", {
            speed: spd,
            book_uid: abState.openBookUid,
            profile: abState.profileSlug,
          });
          if (res?.status) {
            lastHomeServerStatus = res.status;
            if (!window.MidioOfflineAb?.isActive()) renderStatus(res.status);
          }
          if (abState.openBook) {
            abState.openBook.progress = { ...(abState.openBook.progress || {}), playback_speed: spd };
            renderAudiobookDetailModalContent();
          }
          showToast(`${tx("Hastighet:", "Speed:")} ${formatAbSpeed(spd)}`);
        } catch (err) {
          showToast(err.message, true);
        }
      });
    });

    document.getElementById("ab-modal-sleep-eoc-btn")?.addEventListener("click", async () => {
      closeAudiobookDetailDrawers();
      const alreadyOn = lastKnownStatus?.sleep_mode === "end_of_chapter";
      if (window.MidioOfflineAb?.isActive()) {
        await window.MidioOfflineAb.setSleepTimerLocal(alreadyOn ? { minutes: 0 } : { mode: "end_of_chapter" });
        showToast(
          alreadyOn
            ? tx("Sovetimer skrudd av.", "Sleep timer off.")
            : tx("Sovetimer aktiv: toner mykt ned ved kapittelslutt (bokmerke satt).", "Sleep timer set for end of chapter (bookmark saved).")
        );
        if (abState.openBookUid) openAudiobookDetailModal(abState.openBookUid);
        return;
      }
      try {
        const res = await apiRequest(
          "/api/player/sleep",
          "POST",
          alreadyOn ? { minutes: 0 } : { mode: "end_of_chapter", profile: abState.profileSlug }
        );
        if (res?.status) {
          lastHomeServerStatus = res.status;
          renderStatus(res.status);
        }
        showToast(
          alreadyOn
            ? tx("Sovetimer skrudd av.", "Sleep timer off.")
            : tx("Sovetimer aktiv: toner mykt ned ved kapittelslutt (bokmerke satt).", "Sleep timer set for end of chapter (bookmark saved).")
        );
        if (abState.openBookUid) openAudiobookDetailModal(abState.openBookUid);
      } catch (err) {
        showToast(err.message, true);
      }
    });
    document.querySelectorAll(".ab-modal-sleep-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        closeAudiobookDetailDrawers();
        const mins = Number(btn.getAttribute("data-ab-sleep-min") || 0);
        if (window.MidioOfflineAb?.isActive()) {
          await window.MidioOfflineAb.setSleepTimerLocal({ minutes: mins });
          showToast(mins > 0 ? `${tx("Sovetimer:", "Sleep timer:")} ${mins} min` : tx("Sovetimer av", "Sleep timer off"));
          if (abState.openBookUid) openAudiobookDetailModal(abState.openBookUid);
          return;
        }
        try {
          const res = await apiRequest("/api/player/sleep", "POST", { minutes: mins, profile: abState.profileSlug });
          if (res?.status) {
            lastHomeServerStatus = res.status;
            renderStatus(res.status);
          }
          showToast(mins > 0 ? `${tx("Sovetimer:", "Sleep timer:")} ${mins} min` : tx("Sovetimer av", "Sleep timer off"));
          if (abState.openBookUid) openAudiobookDetailModal(abState.openBookUid);
        } catch (err) {
          showToast(err.message, true);
        }
      });
    });

    document.getElementById("ab-add-bookmark-form")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      if (!abState.openBookUid) return;
      const inp = document.getElementById("ab-bookmark-note-input");
      const isPlayingThis = isBookActiveNow(abState.openBookUid);
      const pos = isPlayingThis
        ? Math.max(0, Number(lastKnownStatus?.media_position_sec) || 0)
        : Math.max(0, Number(abState.openBook?.progress?.book_position_sec) || 0);
      const chIdx = isPlayingThis
        ? Number(lastKnownStatus?.audiobook?.chapter_index || 0)
        : Number(abState.openBook?.progress?.chapter_index || 0);
      const chTitle = isPlayingThis
        ? (lastKnownStatus?.audiobook?.chapter_title || "")
        : (abState.openBook?.progress?.chapter_title || "");
      const noteVal = inp?.value?.trim() || tx("Bokmerke", "Bookmark");

      if (abState.offlineOnTheGo && window.MidioOfflineAb) {
        const created = await window.MidioOfflineAb.addLocalBookmark(abState.profileSlug, {
          book_uid: abState.openBookUid,
          book_position_sec: pos,
          chapter_index: chIdx,
          chapter_title: chTitle,
          note: noteVal,
        });
        if (inp) inp.value = "";
        abState.openBookmarks = [...abState.openBookmarks, created].sort(
          (a, b) => (Number(a.book_position_sec) || 0) - (Number(b.book_position_sec) || 0)
        );
        renderAudiobookDetailModalContent();
        showToast(tx("🔖 Bokmerke lagret lokalt (synkroniseres hjemme)!", "🔖 Bookmark saved locally (syncs at home)!"));
        return;
      }

      try {
        const res = await apiRequest("/api/player/audiobooks/bookmarks", "POST", {
          book_uid: abState.openBookUid,
          profile: abState.profileSlug,
          book_position_sec: pos,
          chapter_index: chIdx,
          chapter_title: chTitle,
          note: noteVal,
        });
        if (inp) inp.value = "";
        if (Array.isArray(res?.bookmarks)) {
          abState.openBookmarks = res.bookmarks;
          renderAudiobookDetailModalContent();
        }
        showToast(tx("Bokmerke lagret og synkronisert!", "Bookmark saved and synced!"));
      } catch (err) {
        showToast(err.message, true);
      }
    });

    document.getElementById("ab-modal-edit-form")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      if (!abState.openBookUid) return;
      try {
        const res = await apiRequest(`/api/player/audiobooks/${encodeURIComponent(abState.openBookUid)}/metadata`, "POST", {
          title: document.getElementById("ab-edit-title")?.value?.trim() || "",
          author: document.getElementById("ab-edit-author")?.value?.trim() || "",
          narrator: document.getElementById("ab-edit-narrator")?.value?.trim() || "",
          description: document.getElementById("ab-edit-desc")?.value?.trim() || "",
        });
        if (res?.book) {
          abState.openBook = { ...abState.openBook, ...res.book };
          renderAudiobookDetailModalContent();
        }
        document.getElementById("ab-modal-edit-details")?.removeAttribute("open");
        showToast(tx("Bokinformasjon oppdatert!", "Book metadata updated!"));
        loadAudiobooksOverview(true);
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // Fullskjerm-spillerens dedikerte lydbok-knapper
    document.getElementById("fs-ab-prev-chap-btn")?.addEventListener("click", async () => {
      if (window.MidioOfflineAb?.isActive()) {
        await runWithPlaybackLoading(
          tx("Bytter kapittel...", "Changing chapter..."),
          "LOCAL_AB_CHAP_DELTA:-1",
          () => window.MidioOfflineAb.stepChapterLocal(-1)
        ).catch((err) => showToast(err.message, true));
        return;
      }
      try {
        const res = await apiRequest("/api/player/audiobooks/chapter", "POST", { delta: -1 });
        if (res?.status) {
          lastHomeServerStatus = res.status;
          renderStatus(res.status);
        }
      } catch (err) {
        showToast(err.message, true);
      }
    });
    document.getElementById("fs-ab-next-chap-btn")?.addEventListener("click", async () => {
      if (window.MidioOfflineAb?.isActive()) {
        await runWithPlaybackLoading(
          tx("Bytter kapittel...", "Changing chapter..."),
          "LOCAL_AB_CHAP_DELTA:1",
          () => window.MidioOfflineAb.stepChapterLocal(1)
        ).catch((err) => showToast(err.message, true));
        return;
      }
      try {
        const res = await apiRequest("/api/player/audiobooks/chapter", "POST", { delta: 1 });
        if (res?.status) {
          lastHomeServerStatus = res.status;
          renderStatus(res.status);
        }
      } catch (err) {
        showToast(err.message, true);
      }
    });
    document.getElementById("fs-ab-speed-btn")?.addEventListener("click", async () => {
      const cur = Number(lastKnownStatus?.audiobook?.playback_speed || 1.0);
      let idx = AB_SPEED_STEPS.findIndex((s) => Math.abs(s - cur) < 0.03);
      if (idx < 0) idx = 2;
      const nextSpd = AB_SPEED_STEPS[(idx + 1) % AB_SPEED_STEPS.length];
      if (window.MidioOfflineAb?.isActive()) {
        await window.MidioOfflineAb.setSpeedLocal(nextSpd);
        showToast(`${tx("Hastighet:", "Speed:")} ${formatAbSpeed(nextSpd)}`);
        return;
      }
      try {
        const res = await apiRequest("/api/player/audiobooks/speed", "POST", { speed: nextSpd });
        if (res?.status) {
          lastHomeServerStatus = res.status;
          renderStatus(res.status);
        }
        showToast(`${tx("Hastighet:", "Speed:")} ${formatAbSpeed(nextSpd)}`);
      } catch (err) {
        showToast(err.message, true);
      }
    });
    document.getElementById("fs-ab-bookmark-btn")?.addEventListener("click", async () => {
      const ab = lastKnownStatus?.audiobook;
      if (!ab?.book_uid) return;
      const pos = Math.max(0, Number(lastKnownStatus?.media_position_sec) || 0);
      const noteTxt = `${tx("Hurtigbokmerke", "Quick bookmark")} (${formatCountdown(pos)})`;
      if (abState.offlineOnTheGo && window.MidioOfflineAb) {
        await window.MidioOfflineAb.addLocalBookmark(ab.profile_slug || abState.profileSlug, {
          book_uid: ab.book_uid,
          book_position_sec: pos,
          chapter_index: Number(ab.chapter_index || 0),
          chapter_title: ab.chapter_title || "",
          note: noteTxt,
        });
        showToast(tx("🔖 Bokmerke lagret lokalt!", "🔖 Bookmark saved locally!"));
        return;
      }
      try {
        await apiRequest("/api/player/audiobooks/bookmarks", "POST", {
          book_uid: ab.book_uid,
          profile: ab.profile_slug || abState.profileSlug,
          book_position_sec: pos,
          chapter_index: Number(ab.chapter_index || 0),
          chapter_title: ab.chapter_title || "",
          note: noteTxt,
        });
        showToast(tx("🔖 Bokmerke lagret!", "🔖 Bookmark saved!"));
      } catch (err) {
        showToast(err.message, true);
      }
    });
    document.getElementById("fs-ab-eoc-sleep-btn")?.addEventListener("click", async () => {
      const alreadyOn = lastKnownStatus?.sleep_mode === "end_of_chapter";
      if (window.MidioOfflineAb?.isActive()) {
        await window.MidioOfflineAb.setSleepTimerLocal(alreadyOn ? { minutes: 0 } : { mode: "end_of_chapter" });
        showToast(
          alreadyOn
            ? tx("Sovetimer skrudd av.", "Sleep timer off.")
            : tx("🌙 Toner mykt ned ved kapittelslutt (bokmerke lagret).", "🌙 Fades out at end of chapter (bookmark saved).")
        );
        return;
      }
      try {
        const res = await apiRequest(
          "/api/player/sleep",
          "POST",
          alreadyOn ? { minutes: 0 } : { mode: "end_of_chapter", profile: lastKnownStatus?.audiobook?.profile_slug || abState.profileSlug }
        );
        if (res?.status) {
          lastHomeServerStatus = res.status;
          renderStatus(res.status);
        }
        showToast(
          alreadyOn
            ? tx("Sovetimer skrudd av.", "Sleep timer off.")
            : tx("🌙 Toner mykt ned ved kapittelslutt (bokmerke lagret).", "🌙 Fades out at end of chapter (bookmark saved).")
        );
      } catch (err) {
        showToast(err.message, true);
      }
    });
    document.getElementById("fs-ab-chapters-btn")?.addEventListener("click", () => {
      const uid = lastKnownStatus?.audiobook?.book_uid || "";
      if (uid) openAudiobookDetailModal(uid);
    });
    document.getElementById("fs-ab-handoff-btn")?.addEventListener("click", () => {
      const nextTarget = window.MidioOfflineAb?.isActive() ? "home" : "device";
      setAudiobookPlaybackTarget(nextTarget, { triggerHandoff: true });
    });

    // Koble sanntidshendelser fra lokal lydbokmotor (MidioOfflineAb) + nettleserens online/offline-signal
    if (window.MidioOfflineAb) {
      window.MidioOfflineAb.onStateChange((eventType, detail) => {
        if (eventType === "status") {
          if (window.MidioOfflineAb.isActive()) {
            renderStatus(detail);
          } else if (!abState.offlineOnTheGo && lastHomeServerStatus) {
            renderStatus(lastHomeServerStatus);
          } else {
            renderStatus(detail);
          }
          return;
        }
        if (eventType === "download" && detail?.book_uid) {
          if (detail.state === "deleted") {
            abState.liveDownloads.delete(detail.book_uid);
          } else {
            abState.liveDownloads.set(detail.book_uid, detail);
          }
          if (detail.state === "ready" || detail.state === "deleted" || detail.state === "paused") {
            refreshOfflineMapFromIdb().then(() => {
              renderAudiobooksShelf();
              if (abState.openBookUid === detail.book_uid) renderAudiobookDetailModalContent();
            });
          } else {
            refreshOfflineStorageBadges();
            renderAudiobooksShelf();
            if (abState.openBookUid === detail.book_uid) renderAudiobookDetailModalContent();
          }
          return;
        }
        if (eventType === "progress") {
          refreshOfflineMapFromIdb().then(() => {
            renderListenContinueAudiobook();
            if (activeMainView === "audiobooks") renderAudiobooksShelf();
          });
        }
      });
    }

    window.addEventListener("offline", () => {
      setOfflineOnTheGo(true);
    });
    window.addEventListener("online", () => {
      refreshPlayerStatus(true);
    });
    syncPlaybackTargetButtonsUi();
    refreshOfflineStorageBadges();
  }

  // ===========================================================================
  // TV & FILM — Filmbibliotek (.mkv, .avi, .mpeg, .mp4, .iso m.m.), DVD-ROM & Kinomodus
  // ===========================================================================
  const movieState = {
    subtab: "movies", // "movies" | "cast"
    filter: "all", // "all" | "continue" | "movies" | "series"
    searchQuery: "",
    profileSlug: localStorage.getItem("midio_ab_profile") || "felles",
    profiles: [],
    movies: [],
    series: [],
    continueWatching: [],
    dvd: null,
    dvdRip: null,
    dvdRipPollTimer: null,
    config: {
      cinema_lights_enabled: true,
      tv_audio_mode: "hdmi",
      airplay_lipsync_delay_sec: -2.15,
    },
    nasAuthMode: "anonymous",
    nasFormTouched: false,
    openSeriesKey: "",
    openSeriesSeason: null,
    tvSeekDragging: false,
    // Nettleser-kinospiller
    modalOpen: false,
    modalKind: "movie", // "movie" | "dvd"
    modalMovie: null,
    modalDvdTitle: 1,
    modalDurationSec: 0,
    streamBaseSec: 0,
    isDirectFile: false,
    audioIdx: 0,
    subKey: "",
    browserSeekDragging: false,
    lastProgressSentAt: 0,
  };

  function fmtMovieClock(sec) {
    const s = Math.max(0, Math.floor(Number(sec) || 0));
    const hrs = Math.floor(s / 3600);
    const mins = Math.floor((s % 3600) / 60);
    const rem = s % 60;
    const mm = String(mins).padStart(2, "0");
    const ss = String(rem).padStart(2, "0");
    return hrs > 0 ? `${hrs}:${mm}:${ss}` : `${mm}:${ss}`;
  }

  function switchTvSubtab(subtab) {
    const clean = subtab === "cast" || subtab === "hud" ? subtab : "movies";
    movieState.subtab = clean;
    document.getElementById("tv-subpanel-movies")?.classList.toggle("hidden", clean !== "movies");
    document.getElementById("tv-subpanel-cast")?.classList.toggle("hidden", clean !== "cast");
    document.getElementById("tv-subpanel-hud")?.classList.toggle("hidden", clean !== "hud");
    document.querySelectorAll(".tv-subtab-btn").forEach((btn) => {
      const act = btn.getAttribute("data-tv-subtab") === clean;
      btn.className = act
        ? "tv-subtab-btn rounded-xl bg-amber-500 px-4 py-2 text-xs font-extrabold text-zinc-950 shadow transition"
        : "tv-subtab-btn rounded-xl px-4 py-2 text-xs font-bold text-zinc-300 transition hover:bg-white/10 hover:text-white";
    });
    if (clean === "hud") {
      fetchFamilyHubWidgetsIfNeeded(false);
    }
  }

  async function loadMoviesOverview(forceRescan = false) {
    try {
      const qProf = encodeURIComponent(movieState.profileSlug || "felles");
      const url = `/api/player/movies?profile=${qProf}${forceRescan ? "&rescan=1" : ""}`;
      const data = await apiRequest(url);
      if (!data || !data.ok) return;

      movieState.movies = Array.isArray(data.movies) ? data.movies : [];
      movieState.series = Array.isArray(data.series) ? data.series : [];
      movieState.continueWatching = Array.isArray(data.continue_watching) ? data.continue_watching : [];
      movieState.profiles = Array.isArray(data.profiles) ? data.profiles : [];
      if (data.active_profile?.slug) {
        movieState.profileSlug = String(data.active_profile.slug);
      }
      if (data.config && typeof data.config === "object") {
        movieState.config = { ...movieState.config, ...data.config };
      }
      movieState.dvd = data.dvd || null;
      movieState.dvdRip = data.dvd_rip || null;

      renderMoviesProfileSelector();
      renderMoviesToolbarState();
      renderDvdCards(movieState.dvd, movieState.dvdRip);
      renderMoviesCatalog();
      if (data.tv_movie !== undefined) {
        renderTvMovieRemote(data.tv_movie);
      }
      if (data.nas_config && !movieState.nasFormTouched) {
        renderMovieNasSummary({ ...data.nas_config, mount: data.nas_mount });
      }
      if (movieState.dvdRip?.active) {
        ensureDvdRipPoller();
      }
    } catch (_err) {
      // Stille ved bakgrunnslasting
    }
  }

  function renderMoviesProfileSelector() {
    const sel = document.getElementById("movies-profile-select");
    if (!sel) return;
    clearChildren(sel);
    const list = movieState.profiles.length
      ? movieState.profiles
      : [{ slug: "felles", display_name: "Felles" }];
    list.forEach((p) => {
      const opt = el("option", "", p.display_name || p.slug);
      opt.value = p.slug;
      if (p.slug === movieState.profileSlug) opt.selected = true;
      sel.appendChild(opt);
    });
  }

  function renderMoviesToolbarState() {
    const cBtn = document.getElementById("movies-default-cinema-btn");
    if (cBtn) {
      const on = Boolean(movieState.config.cinema_lights_enabled);
      cBtn.textContent = on
        ? tx("🕯️ Kinomodus: På", "🕯️ Cinema lights: On")
        : tx("🕯️ Kinomodus: Av", "🕯️ Cinema lights: Off");
      cBtn.className = on
        ? "rounded-xl border border-amber-400/40 bg-amber-500/20 px-3 py-2 text-xs font-extrabold text-amber-200 transition hover:bg-amber-500/30"
        : "rounded-xl border border-white/10 bg-white/[0.05] px-3 py-2 text-xs font-bold text-zinc-400 transition hover:text-white";
    }
    document.querySelectorAll(".movie-filter-btn").forEach((b) => {
      const act = b.getAttribute("data-movie-filter") === movieState.filter;
      b.className = act
        ? "movie-filter-btn rounded-lg bg-amber-500 px-3 py-1 text-xs font-extrabold text-zinc-950"
        : "movie-filter-btn rounded-lg px-3 py-1 text-xs font-bold text-zinc-300 hover:text-white";
    });
  }

  function renderDvdCards(dvd, rip) {
    const hasDisc = Boolean(dvd && dvd.disc_present && dvd.disc);
    const isProbing = Boolean(dvd && dvd.probing && !hasDisc);
    const ripActive = Boolean(rip && rip.active);

    // 1. Hurtigkort på forsiden («Hjem») – vises automatisk ved innsatt DVD eller under lesing
    const homeBanner = document.getElementById("dvd-home-banner");
    if (homeBanner) {
      homeBanner.classList.toggle("hidden", !hasDisc && !isProbing);
      const hb = document.getElementById("dvd-home-badge");
      const ht = document.getElementById("dvd-home-title");
      const ha = document.getElementById("dvd-home-actions");
      if (isProbing) {
        if (hb) hb.textContent = tx("Leser DVD-plate...", "Reading DVD disc...");
        if (ht) ht.textContent = tx("Klargjør DVD-Video...", "Preparing DVD-Video...");
        ha?.classList.add("hidden");
      } else if (hasDisc) {
        if (hb) hb.textContent = tx("DVD-film i spilleren", "DVD movie in drive");
        if (ht) ht.textContent = dvd.disc.title || "DVD-Video";
        ha?.classList.remove("hidden");
      }
      syncContinueMediaVisibility();
    }

    if (lastUsbCdStateCache) {
      renderUsbCdView(lastUsbCdStateCache);
    }

    // 2. DVD-ROM-kort i TV & Film
    const card = document.getElementById("movies-dvd-card");
    if (!card) return;
    card.classList.toggle("hidden", !hasDisc && !isProbing && !ripActive);
    if (!hasDisc && !isProbing && !ripActive) return;

    const cssBadge = document.getElementById("movies-dvd-css-badge");
    if (cssBadge && dvd) {
      cssBadge.textContent = isProbing
        ? tx("Leser plate...", "Reading disc...")
        : dvd.libdvdcss_ready
          ? tx("Kryptert DVD klar", "Encrypted DVD ready")
          : tx("Hjemme-DVD klar", "Standard DVD ready");
    }

    const titleEl = document.getElementById("movies-dvd-title");
    const metaEl = document.getElementById("movies-dvd-meta");
    const sel = document.getElementById("movies-dvd-title-select");

    if (isProbing) {
      if (titleEl) titleEl.textContent = tx("Leser DVD-plate...", "Reading DVD disc...");
      if (metaEl) metaEl.textContent = tx("Analyserer titler, lydspor og undertekster på platen...", "Analyzing titles, audio tracks and subtitles on disc...");
    } else if (hasDisc) {
      if (titleEl) titleEl.textContent = dvd.disc.title || "DVD-Film";
      const mins = Math.max(1, Math.round((Number(dvd.disc.main_duration_sec) || 0) / 60));
      const tCount = Array.isArray(dvd.disc.titles) ? dvd.disc.titles.length : 1;
      if (metaEl) {
        metaEl.textContent = `${mins} min hovedfilm • ${tCount} ${tCount === 1 ? "tittel" : "titler/episoder"} på platen`;
      }
      if (sel) {
        const prevVal = sel.value;
        clearChildren(sel);
        (dvd.disc.titles || []).forEach((t) => {
          const isMain = Number(t.title_num) === Number(dvd.disc.main_title_num);
          const opt = el("option", "", `${isMain ? "★ Hovedfilm – " : ""}${t.label || `Tittel ${t.title_num}`}`);
          opt.value = String(t.title_num);
          if (prevVal ? String(t.title_num) === prevVal : isMain) opt.selected = true;
          sel.appendChild(opt);
        });
      }
    } else if (ripActive && titleEl) {
      titleEl.textContent = rip.disc_title || "Ripper DVD...";
    }

    const ripWrap = document.getElementById("movies-dvd-rip-wrap");
    if (ripWrap) {
      ripWrap.classList.toggle("hidden", !ripActive);
      if (ripActive) {
        const pct = Math.max(1, Math.min(100, Number(rip.percent) || 1));
        const lbl = document.getElementById("movies-dvd-rip-label");
        const pctEl = document.getElementById("movies-dvd-rip-pct");
        const bar = document.getElementById("movies-dvd-rip-bar");
        if (lbl) lbl.textContent = `Lagrer ${rip.output_name || "DVD.mkv"} til biblioteket...`;
        if (pctEl) pctEl.textContent = `${pct} %`;
        if (bar && "value" in bar) bar.value = pct;
      }
    }
  }

  function ensureDvdRipPoller() {
    if (movieState.dvdRipPollTimer) return;
    movieState.dvdRipPollTimer = setInterval(async () => {
      try {
        const res = await apiRequest("/api/player/movies?profile=" + encodeURIComponent(movieState.profileSlug || "felles"));
        if (res?.ok) {
          movieState.dvd = res.dvd || null;
          movieState.dvdRip = res.dvd_rip || null;
          renderDvdCards(movieState.dvd, movieState.dvdRip);
          if (!movieState.dvdRip?.active) {
            clearInterval(movieState.dvdRipPollTimer);
            movieState.dvdRipPollTimer = null;
            if (movieState.dvdRip?.error) {
              showToast(movieState.dvdRip.error, true);
            } else if (movieState.dvdRip?.percent >= 100) {
              showToast(tx("DVD ferdig lagret som .mkv i filmbiblioteket!", "DVD saved as .mkv in your movie library!"));
              loadMoviesOverview(true);
            }
          }
        }
      } catch (_e) {}
    }, 1800);
  }

  function renderTvMovieRemote(tvMovie) {
    const card = document.getElementById("movies-tv-remote-card");
    if (!card) return;
    if (!tvMovie) {
      card.classList.add("hidden");
      return;
    }
    card.classList.remove("hidden");

    const titleEl = document.getElementById("movies-tv-now-title");
    const subEl = document.getElementById("movies-tv-now-sub");
    if (titleEl) titleEl.textContent = tvMovie.title || "Film på TV";
    if (subEl) subEl.textContent = tvMovie.subtitle || "HDMI Fullskjerm";

    const pos = Math.max(0, Number(tvMovie.position_sec) || 0);
    const dur = Math.max(0, Number(tvMovie.duration_sec) || 0);
    const posLbl = document.getElementById("movies-tv-pos-label");
    const durLbl = document.getElementById("movies-tv-dur-label");
    const slider = document.getElementById("movies-tv-seek-slider");
    if (posLbl && !movieState.tvSeekDragging) posLbl.textContent = fmtMovieClock(pos);
    if (durLbl) durLbl.textContent = dur > 0 ? fmtMovieClock(dur) : "--:--";
    if (slider && !movieState.tvSeekDragging) {
      slider.max = String(Math.max(100, dur || 100));
      slider.value = String(Math.min(pos, Math.max(100, dur || 100)));
    }

    const pauseBtn = document.getElementById("movies-tv-pause-btn");
    if (pauseBtn) {
      pauseBtn.textContent = tvMovie.paused ? tx("▶ Fortsett", "▶ Resume") : tx("⏸ Pause", "⏸ Pause");
    }

    const cinBtn = document.getElementById("movies-tv-cinema-btn");
    if (cinBtn) {
      const cOn = Boolean(tvMovie.cinema_lights);
      cinBtn.textContent = cOn ? "🕯️ Kinomodus: På" : "🕯️ Kinomodus: Av";
      cinBtn.dataset.active = cOn ? "1" : "0";
      cinBtn.className = cOn
        ? "rounded-xl border border-amber-400/40 bg-amber-500/20 px-3 py-1.5 text-xs font-extrabold text-amber-200 transition hover:bg-amber-500/30"
        : "rounded-xl border border-white/10 bg-white/[0.05] px-3 py-1.5 text-xs font-bold text-zinc-400 transition hover:text-white";
    }

    const amBtn = document.getElementById("movies-tv-audiomode-btn");
    if (amBtn) {
      const isAp = tvMovie.tv_audio_mode === "airplay_lipsync";
      amBtn.textContent = isAp ? "🔊 AirPlay 2 (Leppesynk)" : "🔊 TV-lyd (HDMI)";
      amBtn.dataset.mode = isAp ? "airplay_lipsync" : "hdmi";
    }

    const aSel = document.getElementById("movies-tv-audio-select");
    if (aSel) {
      const tracks = Array.isArray(tvMovie.audio_tracks) && tvMovie.audio_tracks.length
        ? tvMovie.audio_tracks
        : [{ idx: 0, label: "Standard lydspor" }];
      const sig = tracks.map((t) => `${t.idx}:${t.label}`).join("|");
      if (aSel.dataset.sig !== sig) {
        aSel.dataset.sig = sig;
        clearChildren(aSel);
        tracks.forEach((t) => {
          const opt = el("option", "", `🔊 ${t.label || `Lyd ${t.idx + 1}`}`);
          opt.value = String(t.idx);
          aSel.appendChild(opt);
        });
      }
      aSel.value = String(tvMovie.audio_idx || 0);
    }

    const sSel = document.getElementById("movies-tv-sub-select");
    if (sSel) {
      const subs = Array.isArray(tvMovie.subtitle_tracks) ? tvMovie.subtitle_tracks : [];
      const sig = subs.map((s) => `${s.key}:${s.label}`).join("|");
      if (sSel.dataset.sig !== sig) {
        sSel.dataset.sig = sig;
        clearChildren(sSel);
        const offOpt = el("option", "", "💬 Undertekst: Av");
        offOpt.value = "";
        sSel.appendChild(offOpt);
        subs.forEach((s) => {
          const opt = el("option", "", `💬 ${s.label || s.key}`);
          opt.value = String(s.key);
          sSel.appendChild(opt);
        });
      }
      sSel.value = String(tvMovie.sub_key || "");
    }
  }

  function createMovieCardElement(mov, { compactContinue = false } = {}) {
    const prog = mov.progress || null;
    const pos = Number(prog?.position_sec || 0);
    const dur = Math.max(Number(mov.duration_sec || 0), Number(prog?.duration_sec || 0));
    const pct = dur > 0 && pos > 0 ? Math.min(99, Math.max(3, Math.round((pos / dur) * 100))) : 0;

    if (compactContinue) {
      const row = el(
        "div",
        "group flex cursor-pointer items-center gap-3 rounded-2xl border border-white/10 bg-white/[0.04] p-2.5 transition hover:border-amber-400/45 hover:bg-white/[0.07]"
      );
      const img = el("img", "h-20 w-14 shrink-0 rounded-xl bg-zinc-900 object-cover shadow");
      img.loading = "lazy";
      img.src = `/api/player/movies/${encodeURIComponent(mov.uid)}/poster`;
      img.alt = mov.title || "Film";

      const info = el("div", "min-w-0 flex-1");
      const title = el("p", "truncate text-xs font-extrabold text-white", mov.title || "Film");
      const meta = el(
        "p",
        "mt-0.5 text-[11px] font-semibold text-amber-300",
        `${fmtMovieClock(pos)}${dur > 0 ? ` / ${fmtMovieClock(dur)}` : ""}`
      );
      const barWrap = el("div", "mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-white/10");
      const barFill = el("div", "h-full rounded-full bg-amber-400");
      barFill.style.width = `${pct || 15}%`;
      barWrap.appendChild(barFill);

      const btnRow = el("div", "mt-2 flex items-center gap-1.5");
      const webBtn = el(
        "button",
        "rounded-lg bg-amber-500 px-2.5 py-1 text-[11px] font-extrabold text-zinc-950 hover:bg-amber-400",
        "▶ Fortsett her"
      );
      webBtn.type = "button";
      webBtn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        openBrowserCinemaModal({ kind: "movie", movie: mov, startSec: pos });
      });

      const tvBtn = el(
        "button",
        "rounded-lg border border-white/15 bg-white/[0.08] px-2.5 py-1 text-[11px] font-bold text-zinc-100 hover:bg-white/15",
        "📺 På TV"
      );
      tvBtn.type = "button";
      tvBtn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        playMovieOrDvdOnTv({ kind: "movie", movie: mov, startSec: pos });
      });

      btnRow.append(webBtn, tvBtn);
      info.append(title, meta, barWrap, btnRow);
      row.append(img, info);
      row.addEventListener("click", () => openBrowserCinemaModal({ kind: "movie", movie: mov, startSec: pos }));
      return row;
    }

    const card = el(
      "div",
      "group flex flex-col overflow-hidden rounded-2xl border border-white/10 bg-zinc-950/65 shadow-lg transition hover:-translate-y-0.5 hover:border-amber-400/50"
    );
    const posterWrap = el("div", "relative aspect-[2/3] w-full cursor-pointer overflow-hidden bg-zinc-900");
    const img = el("img", "h-full w-full object-cover transition duration-300 group-hover:scale-[1.03]");
    img.loading = "lazy";
    img.src = `/api/player/movies/${encodeURIComponent(mov.uid)}/poster`;
    img.alt = mov.title || "Film";
    posterWrap.appendChild(img);

    const topBadges = el("div", "pointer-events-none absolute inset-x-2 top-2 flex items-center justify-between gap-1");
    const fmtB = el(
      "span",
      "rounded-md bg-black/75 px-1.5 py-0.5 font-mono text-[10px] font-extrabold text-amber-300 backdrop-blur-sm",
      mov.format_badge || "FILM"
    );
    topBadges.appendChild(fmtB);
    if (mov.quality_badge) {
      topBadges.appendChild(
        el(
          "span",
          "rounded-md bg-black/75 px-1.5 py-0.5 font-mono text-[10px] font-bold text-zinc-200 backdrop-blur-sm",
          mov.quality_badge
        )
      );
    } else if (prog?.completed) {
      topBadges.appendChild(
        el("span", "rounded-md bg-emerald-500/85 px-1.5 py-0.5 text-[10px] font-extrabold text-zinc-950", "✓ Sett")
      );
    }
    posterWrap.appendChild(topBadges);

    if (pct > 0) {
      const pWrap = el("div", "absolute inset-x-0 bottom-0 h-1.5 bg-black/70");
      const pFill = el("div", "h-full bg-amber-400");
      pFill.style.width = `${pct}%`;
      pWrap.appendChild(pFill);
      posterWrap.appendChild(pWrap);
    }

    posterWrap.addEventListener("click", () => {
      openBrowserCinemaModal({ kind: "movie", movie: mov, startSec: pos });
    });

    const body = el("div", "flex flex-1 flex-col justify-between p-3");
    const topTxt = el("div", "");
    const titleEl = el("h4", "line-clamp-2 text-xs font-extrabold leading-snug text-white sm:text-sm", mov.title || "Film");
    const subParts = [];
    if (mov.year) subParts.push(String(mov.year));
    if (dur >= 60) subParts.push(`${Math.round(dur / 60)} min`);
    if (Array.isArray(mov.subtitle_tracks) && mov.subtitle_tracks.length) subParts.push("CC");
    const metaEl = el("p", "mt-1 text-[11px] font-medium text-zinc-400", subParts.join(" • ") || mov.source_kind?.toUpperCase() || "");
    topTxt.append(titleEl, metaEl);

    const actions = el("div", "mt-2.5 grid grid-cols-2 gap-1.5");
    const webBtn = el(
      "button",
      "rounded-xl bg-amber-500 px-2 py-1.5 text-[11px] font-extrabold text-zinc-950 shadow transition hover:bg-amber-400",
      pos > 15 ? "📱 Fortsett" : "📱 Se her"
    );
    webBtn.type = "button";
    webBtn.addEventListener("click", () => openBrowserCinemaModal({ kind: "movie", movie: mov, startSec: pos }));

    const tvBtn = el(
      "button",
      "rounded-xl border border-white/15 bg-white/[0.06] px-2 py-1.5 text-[11px] font-extrabold text-zinc-100 transition hover:bg-white/15",
      "📺 På TV"
    );
    tvBtn.type = "button";
    tvBtn.addEventListener("click", () => playMovieOrDvdOnTv({ kind: "movie", movie: mov, startSec: pos }));

    actions.append(webBtn, tvBtn);
    body.append(topTxt, actions);
    card.append(posterWrap, body);
    return card;
  }

  function createSeriesCardElement(seriesGrp) {
    const eps = Array.isArray(seriesGrp.episodes) ? seriesGrp.episodes : [];
    const seasons = new Set(eps.map((e) => e.season_num || 1));
    const card = el(
      "div",
      "group flex cursor-pointer flex-col overflow-hidden rounded-2xl border border-sky-400/25 bg-zinc-950/65 shadow-lg transition hover:-translate-y-0.5 hover:border-sky-400/60"
    );
    const posterWrap = el("div", "relative aspect-[2/3] w-full overflow-hidden bg-zinc-900");
    const img = el("img", "h-full w-full object-cover transition duration-300 group-hover:scale-[1.03]");
    img.loading = "lazy";
    img.src = `/api/player/movies/${encodeURIComponent(seriesGrp.poster_uid)}/poster`;
    img.alt = seriesGrp.title || "Serie";
    posterWrap.appendChild(img);

    const badgeRow = el("div", "absolute inset-x-2 top-2 flex items-center justify-between gap-1");
    badgeRow.appendChild(
      el("span", "rounded-md bg-sky-500/85 px-2 py-0.5 text-[10px] font-extrabold text-zinc-950", "TV-SERIE")
    );
    badgeRow.appendChild(
      el("span", "rounded-md bg-black/75 px-1.5 py-0.5 font-mono text-[10px] font-bold text-zinc-200", `${eps.length} ep.`)
    );
    posterWrap.appendChild(badgeRow);

    const body = el("div", "flex flex-1 flex-col justify-between p-3");
    const titleEl = el("h4", "line-clamp-2 text-xs font-extrabold text-white sm:text-sm", seriesGrp.title || "Serie");
    const metaEl = el(
      "p",
      "mt-1 text-[11px] font-medium text-zinc-400",
      `${seasons.size} ${seasons.size === 1 ? "sesong" : "sesonger"} • ${eps.length} episoder`
    );
    const openBtn = el(
      "button",
      "mt-2.5 w-full rounded-xl border border-sky-400/35 bg-sky-500/15 px-3 py-1.5 text-[11px] font-extrabold text-sky-200 hover:bg-sky-500/25",
      "Velg episode →"
    );
    openBtn.type = "button";
    body.append(el("div", "", [titleEl, metaEl]), openBtn);
    card.append(posterWrap, body);
    card.addEventListener("click", () => openSeriesDrawer(seriesGrp.series_key));
    return card;
  }

  function openSeriesDrawer(seriesKey) {
    const grp = movieState.series.find((s) => s.series_key === seriesKey);
    const drawer = document.getElementById("movies-series-drawer");
    if (!grp || !drawer) return;

    movieState.openSeriesKey = seriesKey;
    const eps = Array.isArray(grp.episodes) ? grp.episodes : [];
    const seasons = [...new Set(eps.map((e) => Number(e.season_num || 1)))].sort((a, b) => a - b);
    if (!seasons.includes(movieState.openSeriesSeason)) {
      movieState.openSeriesSeason = seasons[0] || 1;
    }

    const titleEl = document.getElementById("movies-series-drawer-title");
    if (titleEl) titleEl.textContent = grp.title || "TV-Serie";

    const sBar = document.getElementById("movies-series-seasons-bar");
    if (sBar) {
      clearChildren(sBar);
      seasons.forEach((sNum) => {
        const act = sNum === movieState.openSeriesSeason;
        const b = el(
          "button",
          act
            ? "rounded-xl bg-amber-500 px-3 py-1.5 text-xs font-extrabold text-zinc-950"
            : "rounded-xl border border-white/10 bg-white/[0.05] px-3 py-1.5 text-xs font-bold text-zinc-300 hover:text-white",
          `Sesong ${sNum}`
        );
        b.type = "button";
        b.addEventListener("click", () => {
          movieState.openSeriesSeason = sNum;
          openSeriesDrawer(seriesKey);
        });
        sBar.appendChild(b);
      });
    }

    const epList = document.getElementById("movies-series-episodes-list");
    if (epList) {
      clearChildren(epList);
      const fullByUid = new Map(movieState.movies.map((m) => [m.uid, m]));
      eps
        .filter((e) => Number(e.season_num || 1) === movieState.openSeriesSeason)
        .forEach((ep) => {
          const fullMov = fullByUid.get(ep.uid) || ep;
          const pos = Number(fullMov.progress?.position_sec || 0);
          const row = el(
            "div",
            "flex items-center justify-between gap-2 rounded-xl border border-white/10 bg-black/40 p-3 hover:border-amber-400/40"
          );
          const left = el("div", "min-w-0");
          const code = `S${String(ep.season_num || 1).padStart(2, "0")}E${String(ep.episode_num || 1).padStart(2, "0")}`;
          left.append(
            el("p", "truncate text-xs font-extrabold text-white", `${code} · ${ep.episode_title || ep.title}`),
            el(
              "p",
              "mt-0.5 text-[11px] text-zinc-400",
              `${ep.format_badge || "VIDEO"}${ep.duration_sec ? ` • ${Math.max(1, Math.round(ep.duration_sec / 60))} min` : ""}${pos > 15 ? ` • Fortsett ${fmtMovieClock(pos)}` : ""}`
            )
          );
          const btns = el("div", "flex shrink-0 items-center gap-1.5");
          const wB = el("button", "rounded-lg bg-amber-500 px-2.5 py-1.5 text-[11px] font-extrabold text-zinc-950 hover:bg-amber-400", "📱 Se her");
          wB.type = "button";
          wB.addEventListener("click", () => openBrowserCinemaModal({ kind: "movie", movie: fullMov, startSec: pos }));
          const tB = el("button", "rounded-lg border border-white/15 bg-white/[0.08] px-2.5 py-1.5 text-[11px] font-bold text-white hover:bg-white/15", "📺 TV");
          tB.type = "button";
          tB.addEventListener("click", () => playMovieOrDvdOnTv({ kind: "movie", movie: fullMov, startSec: pos }));
          btns.append(wB, tB);
          row.append(left, btns);
          epList.appendChild(row);
        });
    }
    drawer.classList.remove("hidden");
  }

  function renderMoviesCatalog() {
    const grid = document.getElementById("movies-catalog-grid");
    const emptyState = document.getElementById("movies-empty-state");
    const contSec = document.getElementById("movies-continue-section");
    const contGrid = document.getElementById("movies-continue-grid");
    if (!grid) return;

    const q = (movieState.searchQuery || "").trim().toLowerCase();
    const matchesSearch = (m) => {
      if (!q) return true;
      const hay = `${m.title || ""} ${m.clean_name || ""} ${m.series_title || ""} ${m.year || ""} ${m.format_badge || ""} ${m.quality_badge || ""}`.toLowerCase();
      return hay.includes(q);
    };

    // Fortsett der du slapp-rad øverst
    if (contSec && contGrid) {
      clearChildren(contGrid);
      const showCont = !q && movieState.filter === "all" && movieState.continueWatching.length > 0;
      contSec.classList.toggle("hidden", !showCont);
      if (showCont) {
        movieState.continueWatching.slice(0, 6).forEach((m) => {
          contGrid.appendChild(createMovieCardElement(m, { compactContinue: true }));
        });
      }
    }

    clearChildren(grid);
    let count = 0;

    if (movieState.filter === "continue") {
      movieState.continueWatching.filter(matchesSearch).forEach((m) => {
        grid.appendChild(createMovieCardElement(m));
        count += 1;
      });
    } else if (movieState.filter === "series") {
      movieState.series
        .filter((s) => !q || String(s.title || "").toLowerCase().includes(q))
        .forEach((s) => {
          grid.appendChild(createSeriesCardElement(s));
          count += 1;
        });
    } else if (movieState.filter === "movies") {
      movieState.movies
        .filter((m) => !m.is_series && matchesSearch(m))
        .forEach((m) => {
          grid.appendChild(createMovieCardElement(m));
          count += 1;
        });
    } else {
      // "all": vis frittstående spillefilmer + grupperte TV-serier (eller individuelle treff ved søk)
      if (q) {
        movieState.movies.filter(matchesSearch).forEach((m) => {
          grid.appendChild(createMovieCardElement(m));
          count += 1;
        });
      } else {
        movieState.movies
          .filter((m) => !m.is_series)
          .forEach((m) => {
            grid.appendChild(createMovieCardElement(m));
            count += 1;
          });
        movieState.series.forEach((s) => {
          grid.appendChild(createSeriesCardElement(s));
          count += 1;
        });
      }
    }

    if (emptyState) {
      const totallyEmpty = count === 0 && !movieState.dvd?.disc_present;
      emptyState.classList.toggle("hidden", !totallyEmpty);
    }
  }

  async function playMovieOrDvdOnTv({ kind = "movie", movie = null, dvdTitle = 1, startSec = 0, audioIdx = null, subKey = null }) {
    const pinInput = document.getElementById("tv-inline-pin-input");
    const pinVal = pinInput ? pinInput.value.trim() : "";
    const prog = movie?.progress || null;
    const chosenAudio = audioIdx !== null ? audioIdx : Number(prog?.audio_idx || 0);
    const chosenSub = subKey !== null ? subKey : String(prog?.sub_key || "");

    try {
      showToast(
        kind === "dvd"
          ? tx("Starter DVD-film på HDMI-TV...", "Starting DVD movie on HDMI TV...")
          : tx(`Starter «${movie?.title || "Film"}» på HDMI-TV...`, `Starting "${movie?.title || "Movie"}" on HDMI TV...`)
      );
      const res = await apiRequest("/api/player/movies/play-tv", "POST", {
        kind,
        movie_uid: movie?.uid || "",
        dvd_title: Number(dvdTitle || 1),
        profile: movieState.profileSlug || "felles",
        start_sec: Math.max(0, Math.floor(Number(startSec) || 0)),
        audio_idx: chosenAudio,
        sub_key: chosenSub,
        cinema_lights: Boolean(movieState.config.cinema_lights_enabled),
        tv_audio_mode: movieState.config.tv_audio_mode || "hdmi",
        pin: pinVal,
      });
      if (res?.status) renderStatus(res.status);
      if (res?.tv_movie) renderTvMovieRemote(res.tv_movie);
      if (activeMainView !== "tv") {
        switchMainView("tv");
      }
      switchTvSubtab("movies");
    } catch (err) {
      showToast(err.message, true);
    }
  }

  async function sendTvMovieControl(payload) {
    try {
      const res = await apiRequest("/api/player/movies/control-tv", "POST", payload);
      if (res?.status) renderStatus(res.status);
    } catch (err) {
      showToast(err.message, true);
    }
  }

  // --- Innebygd Nettleser-Kinospiller (støtter både direkte MP4 og sanntids FFmpeg-strømming for MKV/AVI/MPEG/DVD) ---
  function getBrowserMovieTruePosition() {
    const vid = document.getElementById("movie-browser-video");
    if (!vid) return 0;
    const localT = Number.isFinite(vid.currentTime) ? vid.currentTime : 0;
    return movieState.isDirectFile ? localT : movieState.streamBaseSec + localT;
  }

  async function persistBrowserMovieProgress(force = false) {
    if (!movieState.modalOpen || movieState.modalKind !== "movie" || !movieState.modalMovie?.uid) return;
    const now = Date.now();
    if (!force && now - movieState.lastProgressSentAt < 9500) return;
    const pos = Math.floor(getBrowserMovieTruePosition());
    if (pos < 5 && !force) return;
    movieState.lastProgressSentAt = now;
    try {
      await apiRequest("/api/player/movies/progress", "POST", {
        profile: movieState.profileSlug || "felles",
        movie_uid: movieState.modalMovie.uid,
        position_sec: pos,
        duration_sec: movieState.modalDurationSec || 0,
        audio_idx: movieState.audioIdx,
        sub_key: movieState.subKey,
      });
    } catch (_e) {}
  }

  function loadBrowserCinemaStream(targetStartSec, autoPlay = true) {
    const vid = document.getElementById("movie-browser-video");
    if (!vid) return;

    const seek = Math.max(0, Math.floor(Number(targetStartSec) || 0));
    const mov = movieState.modalMovie;
    const subs = movieState.modalKind === "dvd"
      ? (movieState.dvd?.disc?.subtitle_tracks || [])
      : (mov?.subtitle_tracks || []);
    const chosenSubObj = subs.find((s) => String(s.key) === String(movieState.subKey)) || null;
    const burnSubKey = chosenSubObj && chosenSubObj.is_bitmap ? chosenSubObj.key : "";

    const canDirect = Boolean(
      movieState.modalKind === "movie" &&
      mov?.browser_direct_ok &&
      movieState.audioIdx === 0 &&
      !burnSubKey
    );
    movieState.isDirectFile = canDirect;
    movieState.streamBaseSec = canDirect ? 0 : seek;

    // Fjern gamle <track>-elementer
    Array.from(vid.querySelectorAll("track")).forEach((tr) => tr.remove());

    let srcUrl = "";
    if (movieState.modalKind === "dvd") {
      const qs = new URLSearchParams({
        start: String(seek),
        audio: String(movieState.audioIdx),
      });
      if (burnSubKey) qs.set("burn_sub", burnSubKey);
      srcUrl = `/api/player/dvd/stream/${encodeURIComponent(String(movieState.modalDvdTitle))}?${qs.toString()}`;
    } else if (canDirect) {
      srcUrl = `/api/player/movies/${encodeURIComponent(mov.uid)}/stream`;
    } else {
      const qs = new URLSearchParams({
        start: String(seek),
        audio: String(movieState.audioIdx),
      });
      if (burnSubKey) qs.set("burn_sub", burnSubKey);
      srcUrl = `/api/player/movies/${encodeURIComponent(mov.uid)}/stream?${qs.toString()}`;
    }

    vid.src = srcUrl;

    // Legg til WebVTT-undertekst (<track>) for tekstbaserte .srt/.vtt/.ass og innebygde MKV-tekster
    if (movieState.modalKind === "movie" && chosenSubObj && !chosenSubObj.is_bitmap) {
      const tr = document.createElement("track");
      tr.kind = "subtitles";
      tr.label = chosenSubObj.label || "Undertekst";
      tr.srclang = chosenSubObj.lang || "no";
      tr.default = true;
      const trackOffset = canDirect ? 0 : seek;
      tr.src = `/api/player/movies/${encodeURIComponent(mov.uid)}/subtitle/${encodeURIComponent(chosenSubObj.key)}.vtt?start=${trackOffset}`;
      vid.appendChild(tr);
      setTimeout(() => {
        if (vid.textTracks && vid.textTracks[0]) {
          vid.textTracks[0].mode = "showing";
        }
      }, 150);
    }

    vid.load();
    if (canDirect && seek > 1) {
      vid.addEventListener(
        "loadedmetadata",
        () => {
          try {
            vid.currentTime = seek;
          } catch (_e) {}
        },
        { once: true }
      );
    }
    if (autoPlay) {
      vid.play().catch(() => {});
    }
  }

  function openBrowserCinemaModal({ kind = "movie", movie = null, dvdTitle = 1, startSec = 0 }) {
    const modal = document.getElementById("movie-cinema-modal");
    if (!modal) return;

    movieState.modalOpen = true;
    movieState.modalKind = kind;
    movieState.modalMovie = movie;
    movieState.modalDvdTitle = Number(dvdTitle || 1);

    const disc = movieState.dvd?.disc || null;
    const prog = movie?.progress || null;
    movieState.audioIdx = Number(prog?.audio_idx || 0);
    movieState.subKey = String(prog?.sub_key || "");

    // Automatisk velg første norske undertekst hvis ingen er valgt fra før
    const availSubs = kind === "dvd" ? (disc?.subtitle_tracks || []) : (movie?.subtitle_tracks || []);
    if (!movieState.subKey && availSubs.length) {
      const norSub = availSubs.find((s) => /^(no|nor|nb|nob|nn|nno)$/i.test(String(s.lang || "")));
      if (norSub) movieState.subKey = norSub.key;
    }

    let dur = 0;
    if (kind === "dvd" && disc) {
      const tObj = (disc.titles || []).find((t) => Number(t.title_num) === movieState.modalDvdTitle);
      dur = Number(tObj?.duration_sec || disc.main_duration_sec || 0);
    } else if (movie) {
      dur = Number(movie.duration_sec || prog?.duration_sec || 0);
    }
    movieState.modalDurationSec = dur;

    const badgeEl = document.getElementById("movie-modal-badge");
    const yrEl = document.getElementById("movie-modal-year");
    const titleEl = document.getElementById("movie-modal-title");
    if (badgeEl) badgeEl.textContent = kind === "dvd" ? "DVD-ROM" : (movie?.format_badge || "FILM");
    if (yrEl) yrEl.textContent = movie?.year ? String(movie.year) : (movie?.quality_badge || "");
    if (titleEl) titleEl.textContent = kind === "dvd" ? (disc?.title || `DVD Tittel ${dvdTitle}`) : (movie?.title || "Film");

    // Fyll lydspor- og undertekst-velgere i kinomodalen
    const aSel = document.getElementById("movie-browser-audio-select");
    if (aSel) {
      clearChildren(aSel);
      const tracks = kind === "dvd"
        ? (disc?.audio_tracks?.length ? disc.audio_tracks : [{ idx: 0, label: "DVD Lydspor 1" }])
        : (movie?.audio_tracks?.length ? movie.audio_tracks : [{ idx: 0, label: "Standard lydspor" }]);
      tracks.forEach((t) => {
        const opt = el("option", "", `🔊 ${t.label || `Lyd ${t.idx + 1}`}`);
        opt.value = String(t.idx);
        if (Number(t.idx) === movieState.audioIdx) opt.selected = true;
        aSel.appendChild(opt);
      });
    }

    const sSel = document.getElementById("movie-browser-sub-select");
    if (sSel) {
      clearChildren(sSel);
      const offOpt = el("option", "", "💬 Undertekst: Av");
      offOpt.value = "";
      sSel.appendChild(offOpt);
      availSubs.forEach((s) => {
        const opt = el("option", "", `💬 ${s.label || s.key}`);
        opt.value = String(s.key);
        if (String(s.key) === movieState.subKey) opt.selected = true;
        sSel.appendChild(opt);
      });
    }

    const durLbl = document.getElementById("movie-browser-dur-label");
    if (durLbl) durLbl.textContent = dur > 0 ? fmtMovieClock(dur) : "--:--";

    modal.classList.remove("hidden");
    modal.classList.add("flex");
    loadBrowserCinemaStream(startSec, true);
  }

  function closeBrowserCinemaModal() {
    const modal = document.getElementById("movie-cinema-modal");
    const vid = document.getElementById("movie-browser-video");
    if (movieState.modalOpen) {
      persistBrowserMovieProgress(true).then(() => loadMoviesOverview(false));
    }
    movieState.modalOpen = false;
    if (vid) {
      try {
        vid.pause();
        vid.removeAttribute("src");
        vid.load();
      } catch (_e) {}
    }
    if (modal) {
      modal.classList.add("hidden");
      modal.classList.remove("flex");
    }
  }

  function seekBrowserCinemaTo(targetSec) {
    const vid = document.getElementById("movie-browser-video");
    if (!vid) return;
    const maxDur = movieState.modalDurationSec || (Number.isFinite(vid.duration) ? vid.duration : 0);
    const clamped = maxDur > 0 ? Math.max(0, Math.min(maxDur - 1, targetSec)) : Math.max(0, targetSec);
    if (movieState.isDirectFile) {
      try {
        vid.currentTime = clamped;
      } catch (_e) {}
    } else {
      loadBrowserCinemaStream(clamped, !vid.paused);
    }
  }

  // --- Admin: Film-NAS (SMB / NFS) ---
  function setMovieNasAuthMode(mode) {
    movieState.nasAuthMode = mode === "credentials" ? "credentials" : "anonymous";
    const proto = document.getElementById("movie-nas-proto")?.value || "smb";
    const credsWrap = document.getElementById("movie-nas-smb-creds");
    const row = document.getElementById("movie-nas-user-pass-row");
    if (credsWrap) credsWrap.classList.toggle("hidden", proto === "nfs");
    if (row) row.classList.toggle("hidden", proto === "nfs" || movieState.nasAuthMode !== "credentials");
    document.querySelectorAll(".mv-auth-mode-btn").forEach((b) => {
      const act = b.getAttribute("data-mv-auth") === movieState.nasAuthMode;
      b.className = act
        ? "mv-auth-mode-btn rounded-xl bg-amber-500 px-3 py-1.5 text-xs font-extrabold text-zinc-950 shadow"
        : "mv-auth-mode-btn rounded-xl px-3 py-1.5 text-xs font-bold text-zinc-300 hover:text-white";
    });
  }

  function renderMovieNasSummary(info) {
    if (!info) return;
    const badge = document.getElementById("movie-nas-status-badge");
    const msg = document.getElementById("movie-nas-status-msg");
    const mounted = Boolean(info.mount?.mounted);
    if (badge) {
      badge.textContent = mounted ? tx("Tilkoblet", "Mounted") : tx("Ikke tilkoblet", "Not mounted");
      badge.className = mounted
        ? "shrink-0 self-start whitespace-nowrap rounded-full border border-emerald-400/45 bg-emerald-500/20 px-3 py-1 font-mono text-[11px] font-extrabold text-emerald-300"
        : "shrink-0 self-start whitespace-nowrap rounded-full border border-white/12 bg-white/[0.06] px-3 py-1 font-mono text-[11px] font-bold text-zinc-300";
    }
    if (msg) {
      msg.textContent = mounted && info.mount?.source ? `✓ ${info.mount.source}` : "";
    }
    const pEl = document.getElementById("movie-nas-proto");
    const hEl = document.getElementById("movie-nas-host");
    const sEl = document.getElementById("movie-nas-share");
    const subEl = document.getElementById("movie-nas-subdir");
    const uEl = document.getElementById("movie-nas-user");
    const dEl = document.getElementById("movie-nas-domain");
    const vEl = document.getElementById("movie-nas-vers");
    if (pEl && info.protocol) pEl.value = info.protocol;
    if (hEl && info.host !== undefined) hEl.value = info.host || "";
    if (sEl && info.share !== undefined) sEl.value = info.share || "";
    if (subEl && info.subdir !== undefined) subEl.value = info.subdir || "";
    if (uEl && info.username !== undefined) uEl.value = info.username || "";
    if (dEl && info.domain !== undefined) dEl.value = info.domain || "";
    if (vEl && info.smb_version) vEl.value = info.smb_version;
    setMovieNasAuthMode(info.auth_mode || (info.username ? "credentials" : "anonymous"));
  }

  async function loadAdminMovieNas() {
    if (!isAdmin) return;
    try {
      const res = await apiRequest("/api/admin/movies/nas");
      if (res?.ok && !movieState.nasFormTouched) {
        renderMovieNasSummary({ ...(res.nas || {}), mount: res.mount });
      }
    } catch (_e) {}
  }

  function openMovieNasAdminSetup() {
    if (!isAdmin) {
      openModal("login-modal");
      return;
    }
    openModal("admin-modal");
    loadAdminOverview();
    const storageTabBtn = document.querySelector('[data-admin-tab="tab-storage"]');
    if (storageTabBtn) storageTabBtn.click();
    setTimeout(() => {
      const det = document.getElementById("admin-movie-nas-card");
      if (det && "open" in det) det.open = true;
      det?.scrollIntoView({ behavior: "smooth", block: "center" });
    }, 180);
  }

  function bindMoviesAndDvdControls() {
    // Underfaner i TV & Film
    document.querySelectorAll(".tv-subtab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        switchTvSubtab(btn.getAttribute("data-tv-subtab") || "movies");
      });
    });

    // Forside DVD-hurtigkort
    document.getElementById("dvd-home-play-tv-btn")?.addEventListener("click", () => {
      const mainT = movieState.dvd?.disc?.main_title_num || 1;
      playMovieOrDvdOnTv({ kind: "dvd", dvdTitle: mainT });
    });
    document.getElementById("dvd-home-play-web-btn")?.addEventListener("click", () => {
      const mainT = movieState.dvd?.disc?.main_title_num || 1;
      openBrowserCinemaModal({ kind: "dvd", dvdTitle: mainT, startSec: 0 });
    });
    document.getElementById("dvd-home-open-tab-btn")?.addEventListener("click", () => {
      switchMainView("tv");
      switchTvSubtab("movies");
    });

    // Profil, Filter, Søk, Kinomodus & Skann
    document.getElementById("movies-profile-select")?.addEventListener("change", (ev) => {
      movieState.profileSlug = ev.target.value || "felles";
      try {
        localStorage.setItem("midio_ab_profile", movieState.profileSlug);
      } catch (_e) {}
      loadMoviesOverview(false);
    });

    document.querySelectorAll(".movie-filter-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        movieState.filter = btn.getAttribute("data-movie-filter") || "all";
        renderMoviesToolbarState();
        renderMoviesCatalog();
      });
    });

    document.getElementById("movies-search-input")?.addEventListener("input", (ev) => {
      movieState.searchQuery = ev.target.value || "";
      renderMoviesCatalog();
    });

    document.getElementById("movies-default-cinema-btn")?.addEventListener("click", async () => {
      const nextVal = !movieState.config.cinema_lights_enabled;
      movieState.config.cinema_lights_enabled = nextVal;
      renderMoviesToolbarState();
      try {
        await apiRequest("/api/player/movies/config", "POST", { cinema_lights_enabled: nextVal });
        showToast(
          nextVal
            ? tx("Kinomodus på: Smartlys dempes mykt når film startes på TV.", "Cinema mode on: Smart lights dim gently when a TV movie starts.")
            : tx("Kinomodus av: Smartlys endres ikke ved filmstart.", "Cinema mode off.")
        );
      } catch (err) {
        showToast(err.message, true);
      }
    });

    const triggerRescan = async () => {
      try {
        showToast(tx("Skanner filmbiblioteket...", "Scanning movie library..."));
        await apiRequest("/api/player/movies/rescan", "POST", {});
        setTimeout(() => loadMoviesOverview(true), 1200);
      } catch (err) {
        showToast(err.message, true);
      }
    };
    document.getElementById("movies-rescan-btn")?.addEventListener("click", triggerRescan);
    document.getElementById("movies-empty-scan-btn")?.addEventListener("click", triggerRescan);
    document.getElementById("movies-open-nas-btn")?.addEventListener("click", openMovieNasAdminSetup);
    document.getElementById("movies-empty-nas-btn")?.addEventListener("click", openMovieNasAdminSetup);

    document.getElementById("movies-series-drawer-close")?.addEventListener("click", () => {
      document.getElementById("movies-series-drawer")?.classList.add("hidden");
    });

    // Fysisk DVD-ROM knapper
    document.getElementById("movies-dvd-play-tv-btn")?.addEventListener("click", () => {
      const tNum = Number(document.getElementById("movies-dvd-title-select")?.value || movieState.dvd?.disc?.main_title_num || 1);
      playMovieOrDvdOnTv({ kind: "dvd", dvdTitle: tNum });
    });
    document.getElementById("movies-dvd-play-web-btn")?.addEventListener("click", () => {
      const tNum = Number(document.getElementById("movies-dvd-title-select")?.value || movieState.dvd?.disc?.main_title_num || 1);
      openBrowserCinemaModal({ kind: "dvd", dvdTitle: tNum, startSec: 0 });
    });
    document.getElementById("movies-dvd-rip-btn")?.addEventListener("click", async () => {
      const tNum = Number(document.getElementById("movies-dvd-title-select")?.value || movieState.dvd?.disc?.main_title_num || 1);
      const suggested = movieState.dvd?.disc?.title || `DVD Film ${tNum}`;
      const customName = window.prompt(tx("Navn på filmen i biblioteket (.mkv):", "Movie title in library (.mkv):"), suggested);
      if (customName === null) return;
      try {
        const res = await apiRequest("/api/player/dvd/rip/start", "POST", {
          title_num: tNum,
          custom_title: customName.trim(),
        });
        if (res?.rip) {
          movieState.dvdRip = res.rip;
          renderDvdCards(movieState.dvd, movieState.dvdRip);
          ensureDvdRipPoller();
        }
        showToast(tx("Starter tapsfri DVD -> .mkv lagring i bakgrunnen...", "Starting lossless DVD -> .mkv rip in background..."));
      } catch (err) {
        showToast(err.message, true);
      }
    });
    document.getElementById("movies-dvd-rip-cancel-btn")?.addEventListener("click", async () => {
      try {
        await apiRequest("/api/player/dvd/rip/cancel", "POST", {});
        showToast(tx("Avbryter DVD-ripping...", "Cancelling DVD rip..."));
      } catch (err) {
        showToast(err.message, true);
      }
    });
    document.getElementById("movies-dvd-eject-btn")?.addEventListener("click", async () => {
      try {
        await apiRequest("/api/player/dvd/eject", "POST", {});
        showToast(tx("Løste ut DVD-platen.", "Ejected DVD disc."));
        setTimeout(() => loadMoviesOverview(false), 800);
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // HDMI-TV Kinofjernkontroll
    document.getElementById("movies-tv-pause-btn")?.addEventListener("click", () => sendTvMovieControl({ action: "toggle_pause" }));
    document.getElementById("movies-tv-stop-btn")?.addEventListener("click", () => sendTvMovieControl({ action: "stop" }));
    document.getElementById("movies-tv-back30-btn")?.addEventListener("click", () => sendTvMovieControl({ action: "seek_rel", delta_sec: -30 }));
    document.getElementById("movies-tv-fwd30-btn")?.addEventListener("click", () => sendTvMovieControl({ action: "seek_rel", delta_sec: 30 }));
    document.getElementById("movies-tv-prev-chap-btn")?.addEventListener("click", () => sendTvMovieControl({ action: "chapter_prev" }));
    document.getElementById("movies-tv-next-chap-btn")?.addEventListener("click", () => sendTvMovieControl({ action: "chapter_next" }));

    const tvSeek = document.getElementById("movies-tv-seek-slider");
    if (tvSeek) {
      tvSeek.addEventListener("input", () => {
        movieState.tvSeekDragging = true;
        const lbl = document.getElementById("movies-tv-pos-label");
        if (lbl) lbl.textContent = fmtMovieClock(tvSeek.value);
      });
      tvSeek.addEventListener("change", () => {
        const target = Number(tvSeek.value || 0);
        movieState.tvSeekDragging = false;
        sendTvMovieControl({ action: "seek_abs", position_sec: target });
      });
    }

    document.getElementById("movies-tv-audio-select")?.addEventListener("change", (ev) => {
      sendTvMovieControl({ action: "set_audio", audio_idx: Number(ev.target.value || 0) });
    });
    document.getElementById("movies-tv-sub-select")?.addEventListener("change", (ev) => {
      sendTvMovieControl({ action: "set_sub", sub_key: ev.target.value || "" });
    });
    document.getElementById("movies-tv-cinema-btn")?.addEventListener("click", (ev) => {
      const cur = ev.currentTarget.dataset.active === "1";
      sendTvMovieControl({ action: "set_cinema_lights", enabled: !cur });
    });
    document.getElementById("movies-tv-audiomode-btn")?.addEventListener("click", (ev) => {
      const nextMode = ev.currentTarget.dataset.mode === "airplay_lipsync" ? "hdmi" : "airplay_lipsync";
      movieState.config.tv_audio_mode = nextMode;
      sendTvMovieControl({ action: "set_tv_audio_mode", tv_audio_mode: nextMode });
      showToast(
        nextMode === "hdmi"
          ? tx("TV-lyd (HDMI): Direkte lyd med 0 ms forsinkelse.", "TV Audio (HDMI): Direct 0 ms latency.")
          : tx("AirPlay 2 Leppesynk: Video forsinkes automatisk så tale matcher romhøyttalere.", "AirPlay 2 Lip-Sync enabled.")
      );
    });

    // Nettleser-kinospiller modal
    document.getElementById("movie-modal-close-btn")?.addEventListener("click", closeBrowserCinemaModal);
    document.getElementById("movie-cinema-modal")?.addEventListener("click", (ev) => {
      if (ev.target && ev.target.id === "movie-cinema-modal") {
        closeBrowserCinemaModal();
      }
    });
    document.getElementById("movie-modal-send-tv-btn")?.addEventListener("click", () => {
      const curPos = Math.floor(getBrowserMovieTruePosition());
      const kind = movieState.modalKind;
      const mov = movieState.modalMovie;
      const dvdT = movieState.modalDvdTitle;
      const aIdx = movieState.audioIdx;
      const sKey = movieState.subKey;
      closeBrowserCinemaModal();
      playMovieOrDvdOnTv({ kind, movie: mov, dvdTitle: dvdT, startSec: curPos, audioIdx: aIdx, subKey: sKey });
    });

    const vid = document.getElementById("movie-browser-video");
    const playBtn = document.getElementById("movie-browser-play-btn");
    const bSeek = document.getElementById("movie-browser-seek");
    if (vid) {
      vid.addEventListener("play", () => {
        if (playBtn) playBtn.textContent = "⏸ Pause";
      });
      vid.addEventListener("pause", () => {
        if (playBtn) playBtn.textContent = "▶ Spill";
        persistBrowserMovieProgress(true);
      });
      vid.addEventListener("timeupdate", () => {
        const truePos = getBrowserMovieTruePosition();
        const dur = movieState.modalDurationSec || (Number.isFinite(vid.duration) ? vid.duration : 0);
        const posLbl = document.getElementById("movie-browser-pos-label");
        const durLbl = document.getElementById("movie-browser-dur-label");
        if (posLbl && !movieState.browserSeekDragging) posLbl.textContent = fmtMovieClock(truePos);
        if (durLbl && dur > 0) durLbl.textContent = fmtMovieClock(dur);
        if (bSeek && !movieState.browserSeekDragging && dur > 0) {
          bSeek.max = String(Math.floor(dur));
          bSeek.value = String(Math.min(Math.floor(dur), Math.floor(truePos)));
        }
        persistBrowserMovieProgress(false);
      });
    }

    playBtn?.addEventListener("click", () => {
      if (!vid) return;
      if (vid.paused) vid.play().catch(() => {});
      else vid.pause();
    });
    document.getElementById("movie-browser-back15-btn")?.addEventListener("click", () => {
      seekBrowserCinemaTo(getBrowserMovieTruePosition() - 15);
    });
    document.getElementById("movie-browser-fwd30-btn")?.addEventListener("click", () => {
      seekBrowserCinemaTo(getBrowserMovieTruePosition() + 30);
    });
    document.getElementById("movie-browser-fs-btn")?.addEventListener("click", () => {
      const stage = document.getElementById("movie-video-stage");
      if (vid && typeof vid.webkitEnterFullscreen === "function" && !document.fullscreenEnabled) {
        vid.webkitEnterFullscreen();
      } else if (stage && stage.requestFullscreen) {
        if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
        else stage.requestFullscreen().catch(() => {});
      }
    });

    if (bSeek) {
      bSeek.addEventListener("input", () => {
        movieState.browserSeekDragging = true;
        const posLbl = document.getElementById("movie-browser-pos-label");
        if (posLbl) posLbl.textContent = fmtMovieClock(bSeek.value);
      });
      bSeek.addEventListener("change", () => {
        const target = Number(bSeek.value || 0);
        movieState.browserSeekDragging = false;
        seekBrowserCinemaTo(target);
      });
    }

    document.getElementById("movie-browser-audio-select")?.addEventListener("change", (ev) => {
      const curPos = Math.floor(getBrowserMovieTruePosition());
      movieState.audioIdx = Number(ev.target.value || 0);
      loadBrowserCinemaStream(curPos, true);
    });
    document.getElementById("movie-browser-sub-select")?.addEventListener("change", (ev) => {
      const curPos = Math.floor(getBrowserMovieTruePosition());
      movieState.subKey = ev.target.value || "";
      loadBrowserCinemaStream(curPos, true);
    });

    // Admin: Film-NAS (SMB / NFS)
    document.querySelectorAll(".mv-auth-mode-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        movieState.nasFormTouched = true;
        setMovieNasAuthMode(btn.getAttribute("data-mv-auth") || "anonymous");
      });
    });
    document.getElementById("movie-nas-proto")?.addEventListener("change", () => {
      movieState.nasFormTouched = true;
      setMovieNasAuthMode(movieState.nasAuthMode || "anonymous");
    });
    document.getElementById("movie-nas-host")?.addEventListener("blur", () => {
      autoSplitSmbUncInputs(
        document.getElementById("movie-nas-host"),
        document.getElementById("movie-nas-share"),
        document.getElementById("movie-nas-subdir")
      );
    });
    document.getElementById("movie-nas-form")?.addEventListener("input", () => {
      movieState.nasFormTouched = true;
    });
    document.getElementById("movie-nas-form")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      autoSplitSmbUncInputs(
        document.getElementById("movie-nas-host"),
        document.getElementById("movie-nas-share"),
        document.getElementById("movie-nas-subdir")
      );
      const authMode = movieState.nasAuthMode === "credentials" ? "credentials" : "anonymous";
      try {
        showToast(tx("Kobler til Film-NAS (SMB/NFS)...", "Mounting Movie NAS (SMB/NFS)..."));
        const res = await apiRequest("/api/admin/movies/nas", "POST", {
          protocol: document.getElementById("movie-nas-proto")?.value || "smb",
          auth_mode: authMode,
          host: document.getElementById("movie-nas-host")?.value?.trim() || "",
          share: document.getElementById("movie-nas-share")?.value?.trim() || "",
          subdir: document.getElementById("movie-nas-subdir")?.value?.trim() || "",
          username: authMode === "credentials" ? (document.getElementById("movie-nas-user")?.value?.trim() || "") : "",
          password: authMode === "credentials" ? (document.getElementById("movie-nas-pass")?.value || "") : "",
          domain: authMode === "credentials" ? (document.getElementById("movie-nas-domain")?.value?.trim() || "") : "",
          smb_version: document.getElementById("movie-nas-vers")?.value || "auto",
        });
        const pwInp = document.getElementById("movie-nas-pass");
        if (pwInp) pwInp.value = "";
        movieState.nasFormTouched = false;
        renderMovieNasSummary({ ...(res.nas || {}), mount: res.mount });
        showToast(tx("Film-NAS tilkoblet! Skanner filmer i bakgrunnen...", "Movie NAS connected! Indexing movies in background..."));
        setTimeout(() => loadMoviesOverview(true), 1200);
      } catch (err) {
        showToast(err.message, true);
      }
    });
    document.getElementById("movie-nas-unmount-btn")?.addEventListener("click", async () => {
      try {
        const res = await apiRequest("/api/admin/movies/nas/unmount", "POST", {});
        movieState.nasFormTouched = false;
        renderMovieNasSummary({ ...(res.nas || {}), mount: { mounted: false } });
        showToast(tx("Film-NAS koblet fra.", "Movie NAS unmounted."));
        loadMoviesOverview(true);
      } catch (err) {
        showToast(err.message, true);
      }
    });
  }

  // =========================================================================
  // APPLE HIG MODULÆR STARTSIDE, BUNNMENY-TILPASSER & KONTEKSTSTYRT MASKINVARE
  // =========================================================================
  const UI_LAYOUT_STORAGE_KEY = "midio_ui_layout_v2";
  const HOME_MODULES_META = [
    { id: "now_playing", i18nKey: "mod_now_playing", defaultEnabled: false, defaultSpan: "full" },
    { id: "continue_media", i18nKey: "mod_continue_media", defaultEnabled: true, defaultSpan: "full" },
    { id: "favorites", i18nKey: "mod_favorites", defaultEnabled: true, defaultSpan: "full" },
    { id: "sources", i18nKey: "mod_sources", defaultEnabled: true, defaultSpan: "full" },
    { id: "vu_meter", i18nKey: "mod_vu_meter", defaultEnabled: false, defaultSpan: "full" },
    { id: "mood_lights", i18nKey: "mod_mood_lights", defaultEnabled: false, defaultSpan: "half" },
    { id: "podcasts", i18nKey: "mod_podcasts", defaultEnabled: true, defaultSpan: "full" },
    { id: "family_hub", i18nKey: "mod_family_hub", defaultEnabled: false, defaultSpan: "half" },
    { id: "intercom", i18nKey: "mod_intercom", defaultEnabled: false, defaultSpan: "half" },
  ];
  const DOCK_TABS_META = [
    { id: "listen", i18nKey: "tab_listen", locked: true },
    { id: "radio", i18nKey: "tab_radio", locked: false },
    { id: "podcasts", i18nKey: "tab_podcasts", locked: false },
    { id: "audiobooks", i18nKey: "tab_audiobooks", locked: false },
    { id: "library", i18nKey: "tab_sources", locked: false },
    { id: "tv", i18nKey: "tab_tv", locked: false },
  ];

  const UI_LAYOUT_PRESETS = {
    calm: {
      version: 1,
      modules: [
        { id: "now_playing", enabled: false, span: "full" },
        { id: "continue_media", enabled: true, span: "full" },
        { id: "sources", enabled: true, span: "full" },
        { id: "favorites", enabled: true, span: "full" },
        { id: "podcasts", enabled: true, span: "full" },
        { id: "vu_meter", enabled: false, span: "full" },
        { id: "mood_lights", enabled: false, span: "half" },
        { id: "family_hub", enabled: false, span: "half" },
        { id: "intercom", enabled: false, span: "half" },
      ],
      dock_tabs: ["listen", "radio", "podcasts", "audiobooks", "library", "tv"],
      auto_hide_disconnected_sources: true,
    },
    minimal: {
      version: 1,
      modules: [
        { id: "now_playing", enabled: false, span: "full" },
        { id: "favorites", enabled: true, span: "full" },
        { id: "continue_media", enabled: false, span: "full" },
        { id: "sources", enabled: false, span: "full" },
        { id: "vu_meter", enabled: false, span: "full" },
        { id: "mood_lights", enabled: false, span: "half" },
        { id: "podcasts", enabled: false, span: "full" },
        { id: "family_hub", enabled: false, span: "half" },
        { id: "intercom", enabled: false, span: "half" },
      ],
      dock_tabs: ["listen", "radio"],
      auto_hide_disconnected_sources: true,
    },
    family: {
      version: 1,
      modules: [
        { id: "now_playing", enabled: false, span: "full" },
        { id: "continue_media", enabled: true, span: "full" },
        { id: "sources", enabled: true, span: "full" },
        { id: "favorites", enabled: true, span: "full" },
        { id: "podcasts", enabled: true, span: "full" },
        { id: "family_hub", enabled: true, span: "half" },
        { id: "intercom", enabled: true, span: "half" },
        { id: "mood_lights", enabled: false, span: "half" },
        { id: "vu_meter", enabled: false, span: "full" },
      ],
      dock_tabs: ["listen", "radio", "podcasts", "audiobooks", "library", "tv"],
      auto_hide_disconnected_sources: true,
    },
    hifi: {
      version: 1,
      modules: [
        { id: "vu_meter", enabled: true, span: "full" },
        { id: "now_playing", enabled: false, span: "full" },
        { id: "continue_media", enabled: true, span: "full" },
        { id: "sources", enabled: true, span: "full" },
        { id: "favorites", enabled: true, span: "full" },
        { id: "podcasts", enabled: true, span: "full" },
        { id: "mood_lights", enabled: true, span: "half" },
        { id: "family_hub", enabled: false, span: "half" },
        { id: "intercom", enabled: false, span: "half" },
      ],
      dock_tabs: ["listen", "radio", "podcasts", "audiobooks", "library", "tv"],
      auto_hide_disconnected_sources: false,
    },
  };

  let activeUiLayout = null;
  let showAllLibrarySourcesOverride = false;
  let lastFamilyHubWidgetsFetchTs = 0;
  let draggedModuleId = null;

  function normalizeUiLayoutClient(raw) {
    const allowedMods = new Map(HOME_MODULES_META.map((m) => [m.id, m]));
    const allowedTabs = new Set(DOCK_TABS_META.map((d) => d.id));
    const src = raw && typeof raw === "object" ? raw : {};
    const outModules = [];
    const seenMods = new Set();

    if (Array.isArray(src.modules)) {
      src.modules.forEach((entry) => {
        if (!entry || typeof entry !== "object") return;
        const id = String(entry.id || "").trim();
        const meta = allowedMods.get(id);
        if (!meta || seenMods.has(id)) return;
        seenMods.add(id);
        outModules.push({
          id,
          enabled: typeof entry.enabled === "boolean" ? entry.enabled : meta.defaultEnabled,
          span: entry.span === "half" ? "half" : (entry.span === "full" ? "full" : meta.defaultSpan),
        });
      });
    }
    HOME_MODULES_META.forEach((meta) => {
      if (!seenMods.has(meta.id)) {
        outModules.push({
          id: meta.id,
          enabled: meta.defaultEnabled,
          span: meta.defaultSpan,
        });
      }
    });
    if (!outModules.some((m) => m.enabled)) {
      outModules[0].enabled = true;
    }

    const outTabs = ["listen"];
    if (Array.isArray(src.dock_tabs)) {
      src.dock_tabs.forEach((tab) => {
        const tid = String(tab || "").trim();
        if (allowedTabs.has(tid) && !outTabs.includes(tid)) {
          outTabs.push(tid);
        }
      });
    } else {
      DOCK_TABS_META.forEach((d) => {
        if (!outTabs.includes(d.id)) outTabs.push(d.id);
      });
    }

    return {
      version: 1,
      modules: outModules,
      dock_tabs: outTabs,
      auto_hide_disconnected_sources:
        typeof src.auto_hide_disconnected_sources === "boolean"
          ? src.auto_hide_disconnected_sources
          : true,
    };
  }

  function readHouseholdDefaultLayout() {
    const shell = document.getElementById("midio-page-shell");
    const rawAttr = shell?.getAttribute("data-default-ui-layout") || "";
    if (rawAttr) {
      try {
        const parsed = JSON.parse(rawAttr);
        if (parsed && typeof parsed === "object") {
          return normalizeUiLayoutClient(parsed);
        }
      } catch (_e) {}
    }
    return normalizeUiLayoutClient(UI_LAYOUT_PRESETS.calm);
  }

  function loadInitialUiLayout() {
    try {
      const saved = window.localStorage.getItem(UI_LAYOUT_STORAGE_KEY);
      if (saved) {
        const parsed = JSON.parse(saved);
        if (parsed && typeof parsed === "object") {
          return normalizeUiLayoutClient(parsed);
        }
      }
    } catch (_e) {}
    return readHouseholdDefaultLayout();
  }

  function persistLocalUiLayout(layout) {
    activeUiLayout = normalizeUiLayoutClient(layout);
    try {
      window.localStorage.setItem(UI_LAYOUT_STORAGE_KEY, JSON.stringify(activeUiLayout));
    } catch (_e) {}
    applyUiLayoutToDom();
    renderCustomizeModalControls();
  }

  function isHomeModuleEnabled(modId) {
    const layout = activeUiLayout || (activeUiLayout = loadInitialUiLayout());
    const found = layout.modules.find((m) => m.id === modId);
    return Boolean(found && found.enabled);
  }

  function syncContinueMediaVisibility() {
    const sec = document.getElementById("home-mod-continue-media");
    if (!sec) return;
    if (!isHomeModuleEnabled("continue_media")) {
      sec.classList.add("hidden");
      return;
    }
    const abVis = !document.getElementById("listen-continue-audiobook")?.classList.contains("hidden");
    const dvdVis = !document.getElementById("dvd-home-banner")?.classList.contains("hidden");
    const cdVis = !document.getElementById("listen-continue-cd")?.classList.contains("hidden");
    sec.classList.toggle("hidden", !(abVis || dvdVis || cdVis));
  }

  async function fetchFamilyHubWidgetsIfNeeded(force = false) {
    if (!force && Date.now() - lastFamilyHubWidgetsFetchTs < 45000 && latestBentoWidgetsCache) {
      syncBentoWidgetsFromSummary(latestBentoWidgetsCache);
      return;
    }
    lastFamilyHubWidgetsFetchTs = Date.now();
    try {
      const data = await apiRequest("/api/player/tv/widgets");
      if (data && data.widgets) {
        renderTvWidgetsSummary(data.widgets);
      }
    } catch (_e) {}
  }

  function detectConnectedHardwareSources(status) {
    const st = status || lastKnownStatus || {};
    const curSrc = String(st.source || "idle").toLowerCase();
    const cdConnected = Boolean(
      st.usb_cd?.drive_present ||
      st.usb_cd?.disc_present ||
      st.dvd?.drive_present ||
      st.dvd?.disc_present ||
      st.dvd?.probing ||
      movieState.dvd?.drive_present ||
      movieState.dvd?.disc_present ||
      lastUsbCdStateCache?.drive_present ||
      lastUsbCdStateCache?.disc_present ||
      curSrc === "cd"
    );
    const vinylConnected = Boolean(
      (st.line_in?.available && st.line_in?.active_device) ||
      st.line_in?.connected ||
      (Array.isArray(st.line_in?.devices) && st.line_in.devices.length > 0) ||
      curSrc === "line_in" ||
      curSrc === "linein"
    );
    const dabConnected = Boolean(
      st.rtlsdr?.dongle_present ||
      st.rtlsdr?.available ||
      curSrc === "dab_fm" ||
      curSrc === "rtlsdr"
    );
    const nasConnected = Boolean(
      st.nas_music?.enabled ||
      st.nas_enabled ||
      curSrc === "nas"
    );
    return {
      local: true,
      cd: cdConnected,
      vinyl: vinylConnected,
      dab: dabConnected,
      nas: nasConnected,
    };
  }

  function syncHardwareSourceVisibility(status) {
    const layout = activeUiLayout || (activeUiLayout = loadInitialUiLayout());
    const autoHide = Boolean(layout.auto_hide_disconnected_sources);
    const hw = detectConnectedHardwareSources(status);

    // 1. Startside: fysiske kildekort på tvers av temaene
    document.querySelectorAll("#view-listen [data-hw-source]").forEach((node) => {
      const key = node.getAttribute("data-hw-source") || "local";
      if (key === "local") return;
      const shouldHide = autoHide && !hw[key];
      node.classList.toggle("hidden", shouldHide);
    });

    // 1B. Spatial Glass 3-korts utstillingsrad («Kilder»): viser alltid nøyaktig 3 taktile glasskort på iPad/desktop
    const spCd = document.getElementById("spatial-card-cd");
    const spVinyl = document.getElementById("spatial-card-vinyl");
    const spDab = document.getElementById("spatial-card-dab");
    const spFlac = document.getElementById("spatial-card-flac");
    const spRadio = document.getElementById("spatial-card-radio");
    const spAb = document.getElementById("spatial-card-audiobooks");
    if (spFlac && spRadio && spAb) {
      const physVisibleCount = [spCd, spVinyl, spDab].filter(
        (c) => c && !c.classList.contains("hidden")
      ).length;
      // Når 3 fysiske kort (CD, Vinyl, DAB+) vises, hold det til de 3 ikoniske kortene fra theme-spatial.jpg;
      // når færre enn 3 fysiske USB-enheter er tilkoblet, fyll opp til 3 kort med Musikkarkiv, Direkteradio og Lydbøker.
      let slotsLeft = Math.max(0, 3 - physVisibleCount);
      const showFlac = slotsLeft > 0;
      if (showFlac) slotsLeft -= 1;
      const showRadio = slotsLeft > 0;
      if (showRadio) slotsLeft -= 1;
      const showAb = slotsLeft > 0;

      spFlac.classList.toggle("hidden", !showFlac);
      spRadio.classList.toggle("hidden", !showRadio);
      spAb.classList.toggle("hidden", !showAb);
    }

    const sourcesOn = isHomeModuleEnabled("sources");
    document.getElementById("home-mod-sources")?.classList.toggle("hidden", !sourcesOn);
    document.getElementById("nordic-sources-section")?.classList.toggle("hidden", !sourcesOn);
    document.getElementById("roon-tracks-section")?.classList.toggle("hidden", !sourcesOn);

    // 2. Musikk-fanen (#view-library): underfaner for fysiske/eksterne kilder
    let hiddenLibTabsCount = 0;
    document.querySelectorAll("#view-library .lib-subtab-btn[data-hw-source]").forEach((btn) => {
      const key = btn.getAttribute("data-hw-source") || "local";
      const disconnected = !hw[key];
      if (autoHide && disconnected) {
        hiddenLibTabsCount += 1;
      }
      const hideNow = autoHide && disconnected && !showAllLibrarySourcesOverride;
      btn.classList.toggle("hidden", hideNow);
    });

    const moreBtn = document.getElementById("lib-show-all-sources-btn");
    if (moreBtn) {
      moreBtn.classList.toggle("hidden", !(autoHide && hiddenLibTabsCount > 0));
      moreBtn.setAttribute("aria-pressed", showAllLibrarySourcesOverride ? "true" : "false");
      moreBtn.textContent = showAllLibrarySourcesOverride
        ? tx("Skjul frakoblede", "Hide disconnected")
        : tx("Vis alle kilder", "Show all sources");
    }

    const activeSubBtn = document.querySelector("#view-library .lib-subtab-btn.bg-white\\/15");
    if (activeSubBtn && activeSubBtn.classList.contains("hidden")) {
      switchLibrarySubtab("local");
    }
  }

  function applyUiLayoutToDom() {
    const layout = activeUiLayout || (activeUiLayout = loadInitialUiLayout());
    const grid = document.getElementById("home-modules-grid");
    if (grid) {
      layout.modules.forEach((mod) => {
        const sec = grid.querySelector(`[data-home-module="${mod.id}"]`);
        if (!sec) return;
        grid.appendChild(sec);
        const isHalf = mod.span === "half";
        sec.setAttribute("data-span", isHalf ? "half" : "full");
        sec.classList.toggle("lg:col-span-6", isHalf);
        sec.classList.toggle("lg:col-span-12", !isHalf);
        sec.classList.toggle("hidden", !mod.enabled);
      });
    }

    // Synkroniser hovedseksjonene Favoritter og Podkast på tvers av alle 5 temaer
    const favOn = isHomeModuleEnabled("favorites");
    const podOn = isHomeModuleEnabled("podcasts");
    document.querySelector('#theme-spatial-stage [data-home-module="favorites"]')?.classList.toggle("hidden", !favOn);
    document.querySelector('#theme-spatial-stage [data-home-module="podcasts"]')?.classList.toggle("hidden", !podOn);
    document.getElementById("nordic-favorites-section")?.classList.toggle("hidden", !favOn);
    document.getElementById("roon-fav-section")?.classList.toggle("hidden", !favOn);
    document.getElementById("bento-fav-section")?.classList.toggle("hidden", !favOn);

    // Synkroniser bunnmeny / venstreskinne + Roon masthead-faner
    const visibleTabs = new Set(layout.dock_tabs);
    visibleTabs.add("listen");
    document.querySelectorAll(".main-view-tab[data-main-view]").forEach((btn) => {
      const vid = btn.getAttribute("data-main-view") || "";
      btn.classList.toggle("hidden", !visibleTabs.has(vid));
    });
    if (typeof activeMainView === "string" && !visibleTabs.has(activeMainView)) {
      switchMainView("listen");
    }

    syncContinueMediaVisibility();
    syncHardwareSourceVisibility(lastKnownStatus);

    if (isHomeVuModuleVisible()) {
      drawHifiRackVuMeters();
    }
    if (isHomeModuleEnabled("family_hub") || document.documentElement.dataset.theme === "bento") {
      updateBentoClock();
      fetchFamilyHubWidgetsIfNeeded(false);
    }
  }

  function syncModularHomeFromStatus(status) {
    if (!status) return;
    // 1. Vis hurtigkort i Fortsett-modulen når en fysisk lyd-CD står i spilleren
    const cdBanner = document.getElementById("listen-continue-cd");
    if (cdBanner) {
      const hasAudioCd = Boolean(status.usb_cd?.disc_present);
      cdBanner.classList.toggle("hidden", !hasAudioCd);
      if (hasAudioCd) {
        const disc = status.usb_cd?.disc || {};
        const titleEl = document.getElementById("listen-cd-banner-title");
        if (titleEl) {
          titleEl.textContent = [disc.artist, disc.album].filter(Boolean).join(" – ") || tx("Lyd-CD klar", "Audio CD ready");
        }
      }
    }

    // 2. Skjul URL-videokontroller på Kino & TV med mindre en nettvideo faktisk spilles
    const tvUrlRow = document.getElementById("tv-url-transport-row");
    if (tvUrlRow) {
      const webVidActive = Boolean(status.playing && String(status.source || "").toLowerCase() === "video");
      tvUrlRow.classList.toggle("hidden", !webVidActive);
      tvUrlRow.classList.toggle("flex", webVidActive);
    }

    // 3. Synkroniser startsidens Stemning & Romlys-hurtigmodul
    const effMood = resolveEffectiveMoodId(status.atmosphere);
    document.querySelectorAll("[data-home-mood]").forEach((btn) => {
      const act = btn.getAttribute("data-home-mood") === effMood;
      btn.classList.toggle("border-amber-400/70", act);
      btn.classList.toggle("bg-amber-500/15", act);
    });
    document.getElementById("home-mood-off-btn")?.classList.toggle("hidden", effMood === "off");
    const briVal = Number(status.atmosphere?.config?.hue_brightness_pct ?? document.getElementById("mood-light-bri-slider")?.value ?? 65);
    const homeBriSlider = document.getElementById("home-mood-bri-slider");
    const homeBriLbl = document.getElementById("home-mood-bri-val");
    if (homeBriSlider && document.activeElement !== homeBriSlider) {
      homeBriSlider.value = String(briVal);
    }
    if (homeBriLbl) {
      homeBriLbl.textContent = `${briVal}%`;
    }

    // 4. Synkroniser Flåte-hurtigknapp i topplinjen og inne i Rom & Volum-skuffen
    const peerBadge = document.getElementById("fleet-peer-count-badge");
    const peerCount = peerBadge && !peerBadge.classList.contains("hidden") ? Number(peerBadge.textContent || 0) : 0;
    document.getElementById("fleet-switcher-btn")?.classList.toggle("has-fleet-peers", peerCount > 0);
    const spkFleetBtn = document.getElementById("speakers-open-fleet-shortcut");
    const spkFleetPill = document.getElementById("speakers-fleet-count-pill");
    if (spkFleetBtn) {
      spkFleetBtn.classList.toggle("hidden", peerCount <= 0);
      spkFleetBtn.classList.toggle("flex", peerCount > 0);
    }
    if (spkFleetPill) {
      spkFleetPill.textContent = String(peerCount);
    }

    // 5. Vis neste aktive vekkerklokke i Lyd & Søvn-arket hvis tilgjengelig
    const nextAlarmEl = document.getElementById("sound-next-alarm-badge");
    if (nextAlarmEl && status.next_alarm?.time_hhmm) {
      nextAlarmEl.textContent = `${status.next_alarm.time_hhmm}`;
    }

    // 6. Oppdater Yr/Kalender hvis status inneholder tv.widgets
    if (status.tv?.widgets) {
      syncBentoWidgetsFromSummary(status.tv.widgets);
    }

    syncContinueMediaVisibility();
    syncHardwareSourceVisibility(status);
  }

  function renderCustomizeModalControls() {
    const layout = activeUiLayout || (activeUiLayout = loadInitialUiLayout());
    const modList = document.getElementById("customize-modules-list");
    const dockList = document.getElementById("customize-dock-list");
    const autoHideCb = document.getElementById("customize-autohide-hw-cb");
    const trKey = (k, fb) => (window.MidioI18n && window.MidioI18n.t ? window.MidioI18n.t(k) : fb);

    if (autoHideCb) {
      autoHideCb.checked = Boolean(layout.auto_hide_disconnected_sources);
    }

    if (modList) {
      clearChildren(modList);
      layout.modules.forEach((mod, idx) => {
        const meta = HOME_MODULES_META.find((m) => m.id === mod.id);
        if (!meta) return;
        const row = el(
          "div",
          mod.enabled
            ? "glass-inset flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-amber-400/25 px-3 py-2.5"
            : "glass-inset flex flex-wrap items-center justify-between gap-2 rounded-2xl px-3 py-2.5 opacity-70"
        );
        row.draggable = true;
        row.dataset.modId = mod.id;

        row.addEventListener("dragstart", () => {
          draggedModuleId = mod.id;
          row.classList.add("opacity-40");
        });
        row.addEventListener("dragend", () => {
          draggedModuleId = null;
          row.classList.remove("opacity-40");
        });
        row.addEventListener("dragover", (ev) => {
          ev.preventDefault();
        });
        row.addEventListener("drop", (ev) => {
          ev.preventDefault();
          if (!draggedModuleId || draggedModuleId === mod.id) return;
          const nextMods = layout.modules.slice();
          const fromIdx = nextMods.findIndex((m) => m.id === draggedModuleId);
          const toIdx = nextMods.findIndex((m) => m.id === mod.id);
          if (fromIdx < 0 || toIdx < 0) return;
          const [moved] = nextMods.splice(fromIdx, 1);
          nextMods.splice(toIdx, 0, moved);
          persistLocalUiLayout({ ...layout, modules: nextMods });
        });

        const left = el("label", "flex min-w-0 flex-1 cursor-pointer items-center gap-2.5");
        const dragGrip = el("span", "cursor-grab select-none font-mono text-xs text-zinc-500", "⋮⋮");
        const cb = document.createElement("input");
        cb.type = "checkbox";
        cb.checked = Boolean(mod.enabled);
        cb.className = "h-4 w-4 shrink-0 rounded accent-amber-500";
        cb.addEventListener("change", () => {
          const nextMods = layout.modules.map((m) =>
            m.id === mod.id ? { ...m, enabled: cb.checked } : m
          );
          if (!nextMods.some((m) => m.enabled)) {
            showToast(tx("Minst én modul må være synlig på startsiden.", "At least one module must be visible on Home."), true);
            cb.checked = true;
            return;
          }
          persistLocalUiLayout({ ...layout, modules: nextMods });
        });
        left.appendChild(dragGrip);
        left.appendChild(cb);
        left.appendChild(el("span", "truncate text-xs font-extrabold text-white", trKey(meta.i18nKey, mod.id)));

        const controls = el("div", "flex shrink-0 items-center gap-1.5");

        // Breddevalg: Bred vs Halv
        const spanBtn = el(
          "button",
          "rounded-full border border-white/12 bg-white/[0.06] px-2.5 py-1 text-[10.5px] font-bold text-zinc-200 transition hover:bg-white/15",
          mod.span === "half" ? trKey("cust_ui_span_half", "Halv") : trKey("cust_ui_span_full", "Bred")
        );
        spanBtn.type = "button";
        spanBtn.title = tx("Bytt mellom full og halv bredde på store skjermer", "Toggle full or half width on large screens");
        spanBtn.addEventListener("click", () => {
          const nextMods = layout.modules.map((m) =>
            m.id === mod.id ? { ...m, span: m.span === "half" ? "full" : "half" } : m
          );
          persistLocalUiLayout({ ...layout, modules: nextMods });
        });
        controls.appendChild(spanBtn);

        const moveMod = (delta) => {
          const targetIdx = idx + delta;
          if (targetIdx < 0 || targetIdx >= layout.modules.length) return;
          const nextMods = layout.modules.slice();
          const tmp = nextMods[idx];
          nextMods[idx] = nextMods[targetIdx];
          nextMods[targetIdx] = tmp;
          persistLocalUiLayout({ ...layout, modules: nextMods });
        };

        const upBtn = el(
          "button",
          "flex h-7 w-7 items-center justify-center rounded-full border border-white/10 bg-white/[0.05] text-xs font-bold text-zinc-300 transition hover:bg-white/15 disabled:opacity-30",
          "↑"
        );
        upBtn.type = "button";
        upBtn.disabled = idx === 0;
        upBtn.addEventListener("click", () => moveMod(-1));

        const downBtn = el(
          "button",
          "flex h-7 w-7 items-center justify-center rounded-full border border-white/10 bg-white/[0.05] text-xs font-bold text-zinc-300 transition hover:bg-white/15 disabled:opacity-30",
          "↓"
        );
        downBtn.type = "button";
        downBtn.disabled = idx === layout.modules.length - 1;
        downBtn.addEventListener("click", () => moveMod(1));

        controls.appendChild(upBtn);
        controls.appendChild(downBtn);

        row.appendChild(left);
        row.appendChild(controls);
        modList.appendChild(row);
      });
    }

    if (dockList) {
      clearChildren(dockList);
      const activeTabs = new Set(layout.dock_tabs);
      DOCK_TABS_META.forEach((tabMeta) => {
        const lbl = el(
          "label",
          "glass-inset flex cursor-pointer items-center gap-2 rounded-2xl px-3 py-2.5 text-xs font-bold text-white"
        );
        const cb = document.createElement("input");
        cb.type = "checkbox";
        cb.checked = tabMeta.locked || activeTabs.has(tabMeta.id);
        cb.disabled = Boolean(tabMeta.locked);
        cb.className = "h-4 w-4 shrink-0 rounded accent-amber-500";
        cb.addEventListener("change", () => {
          const nextSet = new Set(layout.dock_tabs);
          nextSet.add("listen");
          if (cb.checked) nextSet.add(tabMeta.id);
          else nextSet.delete(tabMeta.id);
          const ordered = DOCK_TABS_META.map((d) => d.id).filter((id) => nextSet.has(id));
          persistLocalUiLayout({ ...layout, dock_tabs: ordered });
        });
        lbl.appendChild(cb);
        lbl.appendChild(el("span", "truncate", trKey(tabMeta.i18nKey, tabMeta.id)));
        dockList.appendChild(lbl);
      });
    }
  }

  function openCustomizeHomeModal() {
    closeAllPopovers();
    document.getElementById("quick-prefs-popover")?.classList.add("hidden");
    renderCustomizeModalControls();
    const modal = document.getElementById("customize-home-modal");
    if (modal) {
      modal.classList.remove("hidden");
      modal.classList.add("flex");
    }
  }

  function closeCustomizeHomeModal() {
    const modal = document.getElementById("customize-home-modal");
    if (modal) {
      modal.classList.add("hidden");
      modal.classList.remove("flex");
    }
  }

  async function saveHouseholdDefaultLayout() {
    if (!isAdmin) {
      closeCustomizeHomeModal();
      openModal("login-modal");
      showToast(
        tx(
          "Lås opp Admin med PIN for å lagre oppsettet som husets standard.",
          "Unlock Admin with PIN to save layout as household default."
        )
      );
      return;
    }
    const layout = activeUiLayout || loadInitialUiLayout();
    try {
      const res = await apiRequest("/api/admin/ui-layout-default", "POST", { layout });
      if (res && res.layout) {
        const shell = document.getElementById("midio-page-shell");
        if (shell) {
          shell.setAttribute("data-default-ui-layout", JSON.stringify(res.layout));
        }
      }
      showToast(
        tx(
          "Lagret som husets standard for nye telefoner og nettbrett!",
          "Saved as household default for new phones and tablets!"
        )
      );
    } catch (err) {
      showToast(err.message, true);
    }
  }

  function bindAppleHigHomeCustomizer() {
    activeUiLayout = loadInitialUiLayout();
    applyUiLayoutToDom();

    // Åpne / lukke tilpassingsmodalen
    ["open-customize-home-btn", "quick-open-customize-btn", "admin-open-customize-btn"].forEach((btnId) => {
      document.getElementById(btnId)?.addEventListener("click", () => {
        if (btnId === "admin-open-customize-btn") {
          closeModal("admin-modal");
        }
        openCustomizeHomeModal();
      });
    });
    ["close-customize-home-btn", "customize-done-btn"].forEach((btnId) => {
      document.getElementById(btnId)?.addEventListener("click", closeCustomizeHomeModal);
    });
    document.getElementById("customize-home-modal")?.addEventListener("click", (ev) => {
      if (ev.target && ev.target.id === "customize-home-modal") {
        closeCustomizeHomeModal();
      }
    });

    // 4 hurtigmaler
    document.querySelectorAll("[data-layout-preset]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const key = btn.getAttribute("data-layout-preset") || "calm";
        const preset = UI_LAYOUT_PRESETS[key] || UI_LAYOUT_PRESETS.calm;
        persistLocalUiLayout(preset);
        showToast(tx("Startside og meny oppdatert!", "Home page and dock updated!"));
      });
    });

    // Bryter for automatisk skjuling av frakoblede fysiske kilder
    document.getElementById("customize-autohide-hw-cb")?.addEventListener("change", (ev) => {
      const layout = activeUiLayout || loadInitialUiLayout();
      showAllLibrarySourcesOverride = false;
      persistLocalUiLayout({
        ...layout,
        auto_hide_disconnected_sources: Boolean(ev.target.checked),
      });
    });

    // Tilbakestill denne skjermen til husets standard
    document.getElementById("customize-reset-device-btn")?.addEventListener("click", () => {
      try {
        window.localStorage.removeItem(UI_LAYOUT_STORAGE_KEY);
      } catch (_e) {}
      showAllLibrarySourcesOverride = false;
      activeUiLayout = readHouseholdDefaultLayout();
      applyUiLayoutToDom();
      renderCustomizeModalControls();
      showToast(tx("Skjermen ble tilbakestilt til standardoppsett.", "Screen reset to default layout."));
    });

    // Lagre som husets standard (fra både tilpassingsmodal og Innstillinger -> Utseende)
    document.getElementById("customize-save-house-btn")?.addEventListener("click", saveHouseholdDefaultLayout);
    document.getElementById("admin-save-house-layout-btn")?.addEventListener("click", saveHouseholdDefaultLayout);
    document.getElementById("admin-open-theme-gallery-btn")?.addEventListener("click", () => {
      closeModal("admin-modal");
      document.getElementById("open-theme-modal-btn")?.click();
    });

    // CD-hurtigkort i Fortsett-modulen
    document.getElementById("listen-cd-banner-play-btn")?.addEventListener("click", () => {
      document.getElementById("spatial-cd-play-btn")?.click();
    });
    document.getElementById("listen-cd-banner-open-btn")?.addEventListener("click", () => {
      switchMainView("library");
      switchLibrarySubtab("cd");
    });

    // Hurtigmodul: Stemning & Romlys på startsiden
    document.querySelectorAll("[data-home-mood]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const mid = btn.getAttribute("data-home-mood") || "";
        document.querySelector(`.mood-preset-card[data-mood-id="${mid}"]`)?.click();
      });
    });
    document.getElementById("home-mood-off-btn")?.addEventListener("click", () => {
      document.getElementById("mood-off-btn")?.click();
    });
    document.getElementById("home-mood-bri-slider")?.addEventListener("input", (ev) => {
      const val = Number(ev.target.value || 65);
      const lbl = document.getElementById("home-mood-bri-val");
      if (lbl) lbl.textContent = `${val}%`;
      const mainBri = document.getElementById("mood-light-bri-slider");
      if (mainBri) {
        mainBri.value = String(val);
        mainBri.dispatchEvent(new Event("input", { bubbles: true }));
      }
    });

    // Familie-modul: åpne TV-hvileskjerm direkte
    document.getElementById("home-open-tv-hud-btn")?.addEventListener("click", () => {
      switchMainView("tv");
      switchTvSubtab("hud");
    });

    // Rom & Volum-skuff: hurtiglenke til andre Midio-bokser i huset
    document.getElementById("speakers-open-fleet-shortcut")?.addEventListener("click", (ev) => {
      ev.stopPropagation();
      togglePopover("fleet-popover");
    });

    // Lyd & Søvn-skuff: snarvei til Vekkerklokke i Innstillinger
    document.getElementById("sound-open-alarms-btn")?.addEventListener("click", () => {
      closeAllPopovers();
      if (!isAdmin) {
        openModal("login-modal");
        return;
      }
      openModal("admin-modal");
      loadAdminOverview();
      document.querySelector('[data-admin-tab="tab-alarms"]')?.click();
    });

    // Musikk-fanen (#view-library): + Legg til musikk, 🎉 Fest-kø og Vis alle kilder
    const uploadZone = document.getElementById("lib-upload-dropzone");
    const uploadBtn = document.getElementById("lib-toggle-upload-btn");
    uploadBtn?.addEventListener("click", () => {
      if (!uploadZone) return;
      switchLibrarySubtab("local");
      const nowHidden = uploadZone.classList.toggle("hidden");
      uploadBtn.setAttribute("aria-expanded", nowHidden ? "false" : "true");
    });
    document.getElementById("view-library")?.addEventListener("dragenter", () => {
      if (uploadZone && uploadZone.classList.contains("hidden")) {
        uploadZone.classList.remove("hidden");
        uploadBtn?.setAttribute("aria-expanded", "true");
      }
    });

    const jbDrawer = document.getElementById("lib-jukebox-drawer");
    const jbBtn = document.getElementById("lib-toggle-jukebox-btn");
    jbBtn?.addEventListener("click", () => {
      if (!jbDrawer) return;
      const nowHidden = jbDrawer.classList.toggle("hidden");
      jbBtn.setAttribute("aria-expanded", nowHidden ? "false" : "true");
    });

    document.getElementById("lib-show-all-sources-btn")?.addEventListener("click", () => {
      showAllLibrarySourcesOverride = !showAllLibrarySourcesOverride;
      syncHardwareSourceVisibility(lastKnownStatus);
    });

    // Oppdater etiketter i tilpassingsmodalen ved språkbytte + Esc-lukking
    window.addEventListener("midio:langchange", () => {
      renderCustomizeModalControls();
      syncHardwareSourceVisibility(lastKnownStatus);
    });
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") {
        const custModal = document.getElementById("customize-home-modal");
        if (custModal && !custModal.classList.contains("hidden")) {
          closeCustomizeHomeModal();
        }
      }
    });
  }

  // --- Event Listeners ---
  const runWhenDomReady = (fn) => {
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", fn, { once: true });
    } else {
      fn();
    }
  };

  runWhenDomReady(() => {
    window.__MIDIO_APP_BOOTED__ = true;

    // 0. Skuddsikker hovednavigasjon i bunndokken (både direkte og delegert, kjøres aller først!)
    document.querySelectorAll(".main-view-tab").forEach((tab) => {
      tab.addEventListener("click", (ev) => {
        ev.preventDefault();
        const view = tab.getAttribute("data-main-view") || "listen";
        switchMainView(view);
      });
    });

    bindAudioSyncControls();

    // Delegerte klikk på hovedfaner, kanalavspilling, favorittstjerne og podkastkort
    document.body.addEventListener("click", (ev) => {
      const target = ev.target instanceof Element ? ev.target : null;
      if (!target) return;

      const navTab = target.closest(".main-view-tab");
      if (navTab) {
        const view = navTab.getAttribute("data-main-view") || "listen";
        if (activeMainView !== view) {
          switchMainView(view);
        }
        return;
      }

      const favBtn = target.closest('[data-action="toggle-favorite"]');
      if (favBtn) {
        ev.preventDefault();
        ev.stopPropagation();
        const slug = favBtn.getAttribute("data-slug");
        if (slug) toggleStationFavorite(slug);
        return;
      }

      const playBtn = target.closest('[data-action="play-station"]');
      if (playBtn) {
        const slug = playBtn.getAttribute("data-slug");
        if (slug) playStation(slug);
        return;
      }

      const podCard = target.closest("[data-podcast-feed-id]");
      if (podCard) {
        const fid = Number(podCard.getAttribute("data-podcast-feed-id") || "0");
        if (fid > 0) openPodcastFeed(fid);
      }
    });

    // Apple Podcasts søk
    document.getElementById("apple-podcast-search-form")?.addEventListener("submit", (ev) => {
      ev.preventDefault();
      const q = document.getElementById("apple-podcast-query")?.value || "";
      searchApplePodcastsCatalog(q);
    });

    // Slutt å følge podkast / skjul episodeliste
    document.getElementById("unfollow-podcast-btn")?.addEventListener("click", async () => {
      if (!currentOpenPodcastFeedId) return;
      if (
        !window.confirm(
          tx(
            `Vil du slutte å følge podkasten «${currentOpenPodcastTitle}»?`,
            `Unfollow podcast "${currentOpenPodcastTitle}"?`
          )
        )
      ) {
        return;
      }
      try {
        await apiRequest(`/api/player/podcasts/${currentOpenPodcastFeedId}`, "DELETE");
        document.getElementById("podcast-episodes-panel")?.classList.add("hidden");
        currentOpenPodcastFeedId = 0;
        await loadPodcastsOverview();
        showToast(tx("Sluttet å følge podkasten.", "Unfollowed podcast."));
      } catch (err) {
        showToast(err.message, true);
      }
    });
    document.getElementById("close-podcast-episodes")?.addEventListener("click", () => {
      document.getElementById("podcast-episodes-panel")?.classList.add("hidden");
    });

    // Kjør maskinvare- og RPi 3/4/5 kompatibilitetstest på nytt
    document.getElementById("run-hw-test-btn")?.addEventListener("click", async () => {
      const btn = document.getElementById("run-hw-test-btn");
      if (btn) {
        btn.disabled = true;
        btn.textContent = tx("Tester...", "Testing...");
      }
      try {
        const res = await apiRequest("/api/admin/hw-test");
        if (res.hardware) renderAdminHardwareReport(res.hardware);
        showToast(tx("Maskinvare- og RPi 3/4/5-sjekk fullført!", "Hardware & RPi 3/4/5 compatibility check completed!"));
      } catch (err) {
        showToast(err.message, true);
      } finally {
        if (btn) {
          btn.disabled = false;
          btn.textContent = tx("Kjør maskinvaretest", "Run hardware check");
        }
      }
    });

    // Gjenopprett standardkanaler i Admin
    document.getElementById("restore-curated-btn")?.addEventListener("click", async () => {
      try {
        const res = await apiRequest("/api/admin/stations/restore", "POST", {});
        await loadAdminOverview();
        const cLabel = getCountryLabel(res.country_code || activeRadioCountry);
        showToast(
          tx(
            `Oppdaterte standardkanaler (${res.restored_count}) for ${cLabel}!`,
            `Restored default stations (${res.restored_count}) for ${cLabel}!`
          )
        );
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // Søk i lokalt bibliotek
    const libSearch = document.getElementById("library-search");
    libSearch?.addEventListener("input", () => {
      if (librarySearchDebounce) clearTimeout(librarySearchDebounce);
      librarySearchDebounce = setTimeout(() => {
        loadLocalLibrary(libSearch.value.trim());
      }, 220);
    });

    // Søk og kategorifiltre for radio
    document.getElementById("station-search")?.addEventListener("input", applyStationFilter);
    document.querySelectorAll(".cat-tab").forEach((tab) => {
      tab.addEventListener("click", () => {
        activeCategory = tab.getAttribute("data-filter-cat") || "all";
        document.querySelectorAll(".cat-tab").forEach((t) => {
          const selected = t === tab;
          t.className = selected
            ? "cat-tab rounded-full bg-white/15 px-3.5 py-1.5 text-xs font-extrabold text-white shadow"
            : "cat-tab rounded-full px-3.5 py-1.5 text-xs font-semibold text-zinc-400 transition hover:text-white";
        });
        applyStationFilter();
      });
    });

    // Høyttaler-, Stemning- og Lyd/Timer-popups fra topplinjen
    document.getElementById("toggle-speakers-popover-btn")?.addEventListener("click", (ev) => {
      ev.stopPropagation();
      togglePopover("speakers-popover");
    });
    document.getElementById("toggle-mood-popover-btn")?.addEventListener("click", (ev) => {
      ev.stopPropagation();
      const sndPop = document.getElementById("sound-popover");
      const isOpenOnAtm = sndPop && !sndPop.classList.contains("hidden") && activeSoundPopoverTab === "atm";
      if (isOpenOnAtm) {
        closeAllPopovers();
      } else {
        switchSoundPopoverTab("atm");
        if (sndPop?.classList.contains("hidden")) {
          togglePopover("sound-popover");
        }
      }
    });
    document.getElementById("toggle-sound-popover-btn")?.addEventListener("click", (ev) => {
      ev.stopPropagation();
      const wasClosed = document.getElementById("sound-popover")?.classList.contains("hidden");
      if (wasClosed) {
        switchSoundPopoverTab("atm");
      }
      togglePopover("sound-popover");
    });
    document.querySelectorAll("[data-close-popover]").forEach((btn) => {
      btn.addEventListener("click", () => closeAllPopovers());
    });
    // Fullskjerm-spiller åpne / minimere / ekte skjerm-fullskjerm
    document.getElementById("open-fullscreen-player-btn")?.addEventListener("click", () => {
      openFullscreenPlayer();
    });
    document.getElementById("close-fullscreen-player-btn")?.addEventListener("click", () => {
      closeFullscreenPlayer();
    });
    // Sveip ned på fullskjerm-spilleren for å minimere (naturlig iOS/mobil-gest)
    const fsModalSwipe = document.getElementById("fullscreen-player-modal");
    if (fsModalSwipe) {
      let fsTouchStartY = 0;
      let fsTouchStartX = 0;
      let fsTouchEligible = false;
      fsModalSwipe.addEventListener(
        "touchstart",
        (ev) => {
          if (ev.touches.length !== 1) return;
          const targetTag = ev.target && ev.target.tagName ? ev.target.tagName.toLowerCase() : "";
          if (targetTag === "input" || targetTag === "button") {
            fsTouchEligible = false;
            return;
          }
          fsTouchEligible = fsModalSwipe.scrollTop <= 2;
          fsTouchStartY = ev.touches[0].clientY;
          fsTouchStartX = ev.touches[0].clientX;
        },
        { passive: true }
      );
      fsModalSwipe.addEventListener(
        "touchend",
        (ev) => {
          if (!fsTouchEligible || !ev.changedTouches.length) return;
          fsTouchEligible = false;
          const dy = ev.changedTouches[0].clientY - fsTouchStartY;
          const dx = Math.abs(ev.changedTouches[0].clientX - fsTouchStartX);
          if (dy > 85 && dy > dx * 1.4) {
            closeFullscreenPlayer();
          }
        },
        { passive: true }
      );
    }
    document.getElementById("fs-native-fullscreen-btn")?.addEventListener("click", () => {
      toggleKioskFullscreen();
    });
    const onNativeFullscreenChange = () => {
      const nativeEl = getNativeFullscreenElement();
      if (!nativeEl && fsKioskActive) {
        releaseScreenWakeLock();
        applyKioskShowcaseUi(false);
      } else {
        window.requestAnimationFrame(refreshAllMarquees);
      }
    };
    document.addEventListener("fullscreenchange", onNativeFullscreenChange);
    document.addEventListener("webkitfullscreenchange", onNativeFullscreenChange);
    document.getElementById("fs-open-speakers-btn")?.addEventListener("click", (ev) => {
      ev.stopPropagation();
      togglePopover("speakers-popover");
    });
    document.getElementById("fs-open-sound-btn")?.addEventListener("click", (ev) => {
      ev.stopPropagation();
      togglePopover("sound-popover");
    });
    document.getElementById("fs-fav-btn")?.addEventListener("click", async () => {
      if (!currentPlayingSlug) return;
      await toggleStationFavorite(currentPlayingSlug);
      syncFullscreenFavoriteBtn();
    });

    // Interaktiv tidslinje-spoling i fullskjerm
    const fsSeekEl = document.getElementById("fs-seek-slider");
    if (fsSeekEl) {
      fsSeekEl.addEventListener("pointerdown", () => {
        fsSeekDragging = true;
      });
      fsSeekEl.addEventListener("input", () => {
        fsSeekDragging = true;
        const previewSec = Math.max(0, Number(fsSeekEl.value) || 0);
        const durSec = Math.max(0, Number(fsSeekEl.max) || 0);
        const fsPosEl = document.getElementById("fs-pos-text");
        const fsRemEl = document.getElementById("fs-rem-text");
        if (fsPosEl) fsPosEl.textContent = formatCountdown(previewSec);
        if (fsRemEl) fsRemEl.textContent = durSec > previewSec ? `-${formatCountdown(durSec - previewSec)}` : "";
      });
      fsSeekEl.addEventListener("change", async () => {
        const targetSec = Math.max(0, Number(fsSeekEl.value) || 0);
        const curSec = Math.max(0, Number(lastKnownStatus?.media_position_sec) || 0);
        fsSeekDragging = false;
        if (window.MidioOfflineAb?.isActive()) {
          await window.MidioOfflineAb.seekAbsoluteLocal(Math.round(targetSec));
          return;
        }
        if (lastKnownStatus?.source === "audiobook") {
          try {
            const res = await apiRequest("/api/player/audiobooks/seek", "POST", { position_sec: Math.round(targetSec) });
            if (res?.status) renderStatus(res.status);
          } catch (err) {
            showToast(err.message, true);
          }
          return;
        }
        const delta = Math.round(targetSec - curSec);
        if (Math.abs(delta) >= 1) {
          await seekMedia(delta);
        }
      });
    }

    document.addEventListener("click", (ev) => {
      const spPop = document.getElementById("speakers-popover");
      const moodPop = document.getElementById("mood-popover");
      const sndPop = document.getElementById("sound-popover");
      const flPop = document.getElementById("fleet-popover");
      const spBtn = document.getElementById("toggle-speakers-popover-btn");
      const moodBtn = document.getElementById("toggle-mood-popover-btn");
      const sndBtn = document.getElementById("toggle-sound-popover-btn");
      const flBtn = document.getElementById("fleet-switcher-btn");
      const fsSpBtn = document.getElementById("fs-open-speakers-btn");
      const fsSndBtn = document.getElementById("fs-open-sound-btn");

      // Bruk composedPath() slik at knapper inne i popupen som oppdaterer sin egen DOM ved klikk aldri lukker popupen!
      const path = typeof ev.composedPath === "function" ? ev.composedPath() : [];
      if (
        (spPop && path.includes(spPop)) ||
        (moodPop && path.includes(moodPop)) ||
        (sndPop && path.includes(sndPop)) ||
        (flPop && path.includes(flPop)) ||
        (spBtn && path.includes(spBtn)) ||
        (moodBtn && path.includes(moodBtn)) ||
        (sndBtn && path.includes(sndBtn)) ||
        (flBtn && path.includes(flBtn)) ||
        (fsSpBtn && path.includes(fsSpBtn)) ||
        (fsSndBtn && path.includes(fsSndBtn))
      ) {
        return;
      }
      const t = ev.target instanceof Element ? ev.target : null;
      if (
        t &&
        (t.closest("#speakers-popover") ||
          t.closest("#mood-popover") ||
          t.closest("#sound-popover") ||
          t.closest("#fleet-popover") ||
          t.closest("#toggle-speakers-popover-btn") ||
          t.closest("#toggle-mood-popover-btn") ||
          t.closest("#toggle-sound-popover-btn") ||
          t.closest("#fleet-switcher-btn") ||
          t.closest("#quick-open-fleet-btn") ||
          t.closest("#bento-open-rooms-btn") ||
          t.closest("[data-theme-open-rooms]") ||
          t.closest("#hifi-dsp-btn") ||
          t.closest("#fs-open-speakers-btn") ||
          t.closest("#fs-open-sound-btn"))
      ) {
        return;
      }
      const spOpen = spPop && !spPop.classList.contains("hidden");
      const moodOpen = moodPop && !moodPop.classList.contains("hidden");
      const sndOpen = sndPop && !sndPop.classList.contains("hidden");
      const flOpen = flPop && !flPop.classList.contains("hidden");
      if (spOpen || moodOpen || sndOpen || flOpen) {
        closeAllPopovers();
      }
    });
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") {
        const spOpen = !document.getElementById("speakers-popover")?.classList.contains("hidden");
        const moodOpen = !document.getElementById("mood-popover")?.classList.contains("hidden");
        const sndOpen = !document.getElementById("sound-popover")?.classList.contains("hidden");
        const flOpen = !document.getElementById("fleet-popover")?.classList.contains("hidden");
        if (spOpen || moodOpen || sndOpen || flOpen) {
          closeAllPopovers();
          return;
        }
        const adminOpen = !document.getElementById("admin-modal")?.classList.contains("hidden");
        const loginOpen = !document.getElementById("login-modal")?.classList.contains("hidden");
        if (!adminOpen && !loginOpen && !document.getElementById("fullscreen-player-modal")?.classList.contains("hidden")) {
          if (fsKioskActive) {
            toggleKioskFullscreen();
          } else {
            closeFullscreenPlayer();
          }
        }
      }
    });

    // Spoling (-60s / -15s / +30s / +60s) både i bunnpanel og fullskjerm
    document.getElementById("btn-seek-back")?.addEventListener("click", () => seekMedia(-15));
    document.getElementById("btn-seek-fwd")?.addEventListener("click", () => seekMedia(30));
    document.getElementById("fs-btn-back60")?.addEventListener("click", () => seekMedia(-60));
    document.getElementById("fs-btn-back15")?.addEventListener("click", () => seekMedia(-15));
    document.getElementById("fs-btn-fwd30")?.addEventListener("click", () => seekMedia(30));
    document.getElementById("fs-btn-fwd60")?.addEventListener("click", () => seekMedia(60));

    // Spill/Stopp og mute (bunnpanel, mobil-mute i Høyttalere-popup og fullskjerm-spiller)
    document.getElementById("btn-stop-playback")?.addEventListener("click", togglePlayOrFirstFavorite);
    document.getElementById("fs-btn-stop")?.addEventListener("click", togglePlayOrFirstFavorite);
    const toggleMuteHandler = async () => {
      await pushVolume(currentVolume, !currentMuted);
      await refreshPlayerStatus(true);
    };
    document.getElementById("btn-mute-toggle")?.addEventListener("click", toggleMuteHandler);
    document.getElementById("mobile-mute-btn")?.addEventListener("click", toggleMuteHandler);
    document.getElementById("fs-btn-mute")?.addEventListener("click", toggleMuteHandler);

    // Lagre ny rom-scene
    document.getElementById("btn-save-room-preset")?.addEventListener("click", async () => {
      const name = window.prompt(
        tx(
          "Navn på rom-scene (f.eks. Morgen, Kjøkken + Stue, Hele huset):",
          "Name for room scene (e.g. Morning, Kitchen + Living Room, Whole House):"
        )
      );
      if (!name || !name.trim()) return;
      try {
        await apiRequest("/api/player/presets/save", "POST", { name: name.trim() });
        lastPresetsSignature = "";
        await refreshPlayerStatus(true);
        showToast(tx(`Lagret rom-scenen «${name.trim()}»!`, `Saved room scene "${name.trim()}"!`));
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // Søk etter utgående Bluetooth-høyttalere fra Høyttalere-popupen
    document.getElementById("btn-scan-bt-speakers")?.addEventListener("click", (ev) => {
      ev.stopPropagation();
      scanAndRenderBluetoothSpeakers();
    });

    // DSP / 10-bånds EQ hurtigprofil-knapper
    document.querySelectorAll(".dsp-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const profile = btn.getAttribute("data-dsp-profile") || "flat";
        const outKey = document.getElementById("eq-output-select")?.value || "";
        try {
          const res = await apiRequest("/api/player/eq", "POST", {
            preset: profile,
            output_key: outKey || undefined,
          });
          if (res.dsp) renderEqAndDspState(res.dsp);
          showToast(tx(`Lydprofil satt til ${getDspLabel(profile)}`, `Sound profile set to ${getDspLabel(profile)}`));
        } catch (err) {
          showToast(err.message, true);
        }
      });
    });

    // Volumslider (desktop bunnpanel, mobil Høyttalere-popup og fullskjerm-spiller) og +/- knapper
    const handleVolumeInput = (rawVal) => {
      const val = Number(rawVal);
      const volSliderEl = document.getElementById("volume-slider");
      const mobSliderEl = document.getElementById("mobile-volume-slider");
      const fsSliderEl = document.getElementById("fs-volume-slider");
      const volVal = document.getElementById("volume-value");
      const mobVolVal = document.getElementById("mobile-volume-value");
      const fsVolVal = document.getElementById("fs-volume-value");
      if (volSliderEl && Number(volSliderEl.value) !== val) volSliderEl.value = String(val);
      if (mobSliderEl && Number(mobSliderEl.value) !== val) mobSliderEl.value = String(val);
      if (fsSliderEl && Number(fsSliderEl.value) !== val) fsSliderEl.value = String(val);
      if (volVal) volVal.textContent = `${val} %`;
      if (mobVolVal) mobVolVal.textContent = `${val} %`;
      if (fsVolVal) fsVolVal.textContent = `${val} %`;
      if (volumeDebounce) clearTimeout(volumeDebounce);
      volumeDebounce = setTimeout(async () => {
        await pushVolume(val);
        volumeDebounce = null;
      }, 140);
    };
    document.getElementById("volume-slider")?.addEventListener("input", (ev) => handleVolumeInput(ev.target.value));
    document.getElementById("mobile-volume-slider")?.addEventListener("input", (ev) => handleVolumeInput(ev.target.value));
    document.getElementById("fs-volume-slider")?.addEventListener("input", (ev) => handleVolumeInput(ev.target.value));

    document.querySelectorAll("[data-vol-step]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const step = Number(btn.getAttribute("data-vol-step") || "0");
        pushVolume(currentVolume + step, browserAudioMode === "only" ? true : false);
      });
    });

    // Lokal avspilling på denne enheten (Nettleser: Av / Kun her / Her + Pi)
    document.querySelectorAll(".browser-audio-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const mode = btn.getAttribute("data-browser-audio") || "off";
        setBrowserAudioMode(mode);
      });
    });

    const browserAudioEl = document.getElementById("browser-local-audio");
    if (browserAudioEl) {
      browserAudioEl.addEventListener("playing", () => {
        if (browserAudioMode !== "off") {
          const roomsOn = hasActiveRemoteRooms();
          setBrowserAudioProgress(false);
          showToast(
            browserAudioMode === "only"
              ? tx("Spiller nå kun på denne enheten!", "Now playing on this device only!")
              : roomsOn
                ? tx("Spiller nå både her, på Pi og i valgte rom!", "Now playing here, on Pi, and in selected rooms!")
                : tx("Spiller nå både på denne enheten og på Pi!", "Now playing both on this device and on Pi!")
          );
        }
      });
      browserAudioEl.addEventListener("waiting", () => {
        if (browserAudioMode !== "off" && activeBrowserStreamKey) {
          setBrowserAudioProgress(true, tx("Buffrer lydstrøm...", "Buffering audio stream..."));
        }
      });
      browserAudioEl.addEventListener("error", () => {
        if (browserAudioBuffering) {
          setBrowserAudioProgress(false);
        }
      });
    }

    // Sleep-timer knapper
    document.querySelectorAll(".sleep-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const mins = Number(btn.getAttribute("data-sleep-min") || "0");
        if (window.MidioOfflineAb?.isActive()) {
          await window.MidioOfflineAb.setSleepTimerLocal({ minutes: mins });
          showToast(
            mins > 0
              ? tx(`Sleep-timer satt til ${mins} minutter.`, `Sleep timer set to ${mins} minutes.`)
              : tx("Sleep-timer deaktivert.", "Sleep timer disabled.")
          );
          return;
        }
        try {
          await apiRequest("/api/player/sleep", "POST", { minutes: mins });
          await refreshPlayerStatus(true);
          showToast(
            mins > 0
              ? tx(`Sleep-timer satt til ${mins} minutter.`, `Sleep timer set to ${mins} minutes.`)
              : tx("Sleep-timer deaktivert.", "Sleep timer disabled.")
          );
        } catch (err) {
          showToast(err.message, true);
        }
      });
    });

    // Admin åpne/lukke modaler
    document.getElementById("open-admin-btn")?.addEventListener("click", async () => {
      if (isAdmin) {
        openModal("admin-modal");
        await loadAdminOverview();
      } else {
        openModal("login-modal");
        document.getElementById("admin-pin-input")?.focus();
      }
    });

    document.querySelectorAll("[data-close-modal]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = btn.getAttribute("data-close-modal");
        if (target) closeModal(target);
      });
    });

    // Admin login
    document.getElementById("admin-login-form")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const input = document.getElementById("admin-pin-input");
      const errEl = document.getElementById("login-error-msg");
      if (errEl) errEl.classList.add("hidden");
      try {
        await apiRequest("/api/admin/login", "POST", { pin: input ? input.value : "" });
        isAdmin = true;
        if (input) input.value = "";
        const btnText = document.getElementById("admin-btn-text");
        if (btnText) {
          btnText.setAttribute("data-i18n", "header_settings");
          btnText.textContent = tx("Innstillinger", "Settings");
        }
        closeModal("login-modal");
        loadTvOverview();
        if (pendingHotspotPayload) {
          const hsPayload = pendingHotspotPayload;
          pendingHotspotPayload = null;
          await applyHotspotConfig(hsPayload);
          return;
        }
        if (pendingConferencePayload) {
          const confPayload = pendingConferencePayload;
          pendingConferencePayload = null;
          await applyConferenceConfig(confPayload);
          return;
        }
        if (pendingCountrySwitch) {
          const targetCode = pendingCountrySwitch;
          pendingCountrySwitch = "";
          await applyRadioCountryPack(targetCode);
          return;
        }
        openModal("admin-modal");
        let focusAfterLoad = "";
        if (pendingAdminTabAfterLogin) {
          const tId = pendingAdminTabAfterLogin;
          focusAfterLoad = pendingAdminFocusSelector;
          pendingAdminTabAfterLogin = "";
          pendingAdminFocusSelector = "";
          activateAdminTab(tId);
        } else if (openAdminToCountryTab) {
          openAdminToCountryTab = false;
          activateAdminTab("tab-stations");
        }
        await loadAdminOverview();
        if (focusAfterLoad) {
          document.querySelector(focusAfterLoad)?.focus();
        }
      } catch (err) {
        if (errEl) {
          if (err.retryAfterSec > 0) {
            let rem = Math.ceil(err.retryAfterSec);
            const submitBtn = document.querySelector("#admin-login-form button[type='submit']");
            if (window._midioAdminLockTimer) clearInterval(window._midioAdminLockTimer);
            const tick = () => {
              if (rem <= 0) {
                clearInterval(window._midioAdminLockTimer);
                window._midioAdminLockTimer = null;
                if (submitBtn) submitBtn.disabled = false;
                errEl.classList.add("hidden");
                return;
              }
              if (submitBtn) submitBtn.disabled = true;
              const mins = Math.floor(rem / 60);
              const secs = rem % 60;
              const waitLabel = mins > 0
                ? (secs > 0 ? `${mins} min ${secs} sek` : `${mins} min`)
                : `${secs} sek`;
              errEl.textContent = tx(
                `For mange feil forsøk. Vent ${waitLabel} før du prøver igjen.`,
                `Too many failed attempts. Wait ${waitLabel} before trying again.`
              );
              errEl.classList.remove("hidden");
              rem -= 1;
            };
            tick();
            window._midioAdminLockTimer = setInterval(tick, 1000);
          } else {
            errEl.textContent = trB(err.message);
            errEl.classList.remove("hidden");
          }
        }
      }
    });

    // Admin logout
    document.getElementById("admin-logout-btn")?.addEventListener("click", async () => {
      const res = await apiRequest("/api/admin/logout", "POST", {});
      isAdmin = false;
      if (res && res.locked_now) {
        window.location.replace("/");
        return;
      }
      const btnText = document.getElementById("admin-btn-text");
      if (btnText) {
        btnText.setAttribute("data-i18n", "header_admin");
        btnText.textContent = tx("Admin", "Admin");
      }
      closeModal("admin-modal");
      showToast(tx("Admin-modus låst.", "Admin mode locked."));
    });

    // Lås side igjen for vanlig bruker som har låst opp med Tilgangs-PIN
    document.getElementById("access-relock-btn")?.addEventListener("click", async () => {
      try {
        await apiRequest("/api/access/lock", "POST", {});
        window.location.replace("/");
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // Admin faner
    document.querySelectorAll(".admin-tab-btn").forEach((tabBtn) => {
      tabBtn.addEventListener("click", () => {
        const targetId = tabBtn.getAttribute("data-admin-tab");
        if (targetId) activateAdminTab(targetId);
      });
    });

    // Klikk på varsel om standard PIN -> hopp direkte til Sikkerhet & PIN
    document.getElementById("default-pin-alert")?.addEventListener("click", () => {
      activateAdminTab("tab-security");
      document.getElementById("new-admin-pin")?.focus();
    });

    // Hurtigknapp for Bluetooth nederst i Spiller-cockpit -> åpner Bluetooth-kortet i Innstillinger
    document.getElementById("cockpit-bt-btn")?.addEventListener("click", async () => {
      if (isAdmin) {
        openModal("admin-modal");
        activateAdminTab("tab-hardware");
        await loadAdminOverview();
        document.getElementById("bt-start-pair-btn")?.scrollIntoView({ behavior: "smooth", block: "center" });
      } else {
        pendingAdminTabAfterLogin = "tab-hardware";
        openModal("login-modal");
        document.getElementById("admin-pin-input")?.focus();
        showToast(tx("Skriv inn Admin-PIN for å åpne 2-minutters Bluetooth-paring.", "Enter Admin PIN to open 2-minute Bluetooth pairing."));
      }
    });

    // Bluetooth paring
    document.getElementById("bt-start-pair-btn")?.addEventListener("click", async () => {
      showProgressToast(tx("Åpner Bluetooth-paring i 2 minutter...", "Opening Bluetooth pairing for 2 minutes..."));
      try {
        const res = await apiRequest("/api/admin/bluetooth/pair", "POST", { action: "start" });
        renderAdminBluetooth(res.bluetooth);
        await refreshPlayerStatus(true);
        showToast(
          tx(
            "Bluetooth er nå synlig i 2 minutter – velg enheten på telefonen din!",
            "Bluetooth is now discoverable for 2 minutes – select the device on your phone!"
          )
        );
      } catch (err) {
        showToast(err.message, true);
      }
    });
    document.getElementById("bt-stop-pair-btn")?.addEventListener("click", async () => {
      showProgressToast(tx("Lukker paringsmodus...", "Closing pairing mode..."));
      try {
        const res = await apiRequest("/api/admin/bluetooth/pair", "POST", { action: "stop" });
        renderAdminBluetooth(res.bluetooth);
        await refreshPlayerStatus(true);
        showToast(tx("Bluetooth-paring lukket.", "Bluetooth pairing closed."));
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // HDMI-CEC kontroll
    document.getElementById("cec-wake-btn")?.addEventListener("click", async () => {
      try {
        const res = await apiRequest("/api/admin/cec", "POST", { action: "wake" });
        renderAdminCecAndKnob(res.cec, null);
        showToast(tx("Sendte HDMI-CEC vekkekommando til forsterker/TV.", "Sent HDMI-CEC wake command to amplifier/TV."));
      } catch (err) {
        showToast(err.message, true);
      }
    });
    document.getElementById("cec-standby-btn")?.addEventListener("click", async () => {
      try {
        const res = await apiRequest("/api/admin/cec", "POST", { action: "standby" });
        renderAdminCecAndKnob(res.cec, null);
        showToast(tx("Sendte HDMI-CEC standby til forsterker/TV.", "Sent HDMI-CEC standby to amplifier/TV."));
      } catch (err) {
        showToast(err.message, true);
      }
    });
    document.getElementById("cec-autowake-cb")?.addEventListener("change", async (ev) => {
      try {
        const res = await apiRequest("/api/admin/cec", "POST", { auto_wake: Boolean(ev.target.checked) });
        renderAdminCecAndKnob(res.cec, null);
        showToast(
          ev.target.checked
            ? tx("HDMI-CEC auto-vekk aktivert.", "HDMI-CEC auto-wake enabled.")
            : tx("HDMI-CEC auto-vekk deaktivert.", "HDMI-CEC auto-wake disabled.")
        );
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // Fysisk Volumhjul & GPIO Rotary Encoder
    document.getElementById("knob-config-form")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      try {
        const res = await apiRequest("/api/admin/knob", "POST", {
          usb_hid_enabled: Boolean(document.getElementById("knob-usb-cb")?.checked),
          gpio_enabled: Boolean(document.getElementById("knob-gpio-cb")?.checked),
          pin_clk: Number(document.getElementById("knob-pin-clk")?.value || "17"),
          pin_dt: Number(document.getElementById("knob-pin-dt")?.value || "27"),
          pin_sw: Number(document.getElementById("knob-pin-sw")?.value || "22"),
        });
        renderAdminCecAndKnob(null, res.hardware_knob);
        showToast(tx("Volumhjul-innstillinger lagret!", "Volume dial settings saved!"));
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // Skann lokalt musikkbibliotek på nytt
    document.getElementById("library-rescan-btn")?.addEventListener("click", async () => {
      try {
        await apiRequest("/api/admin/library/rescan", "POST", {});
        showToast(tx("Skanner musikkbiblioteket i bakgrunnen...", "Scanning music library in background..."));
        if (activeMainView === "library") {
          setTimeout(() => loadLocalLibrary(""), 1500);
        }
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // Simulator-knapper (kun dev)
    document.querySelectorAll("[data-sim-source]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const src = btn.getAttribute("data-sim-source");
        try {
          const res = await apiRequest("/api/admin/simulator/event", "POST", { source: src, event: "start" });
          renderStatus(res.status);
          showToast(tx(`Simulerte innkommende ${getSourceLabel(src)}`, `Simulated incoming ${getSourceLabel(src)}`));
        } catch (err) {
          showToast(err.message, true);
        }
      });
    });

    // Opprett alarm (med valgfri rom-scene)
    document.getElementById("alarm-create-form")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      let bitmask = 0;
      document.querySelectorAll('#alarm-days input[type="checkbox"]:checked').forEach((cb) => {
        bitmask |= Number(cb.value);
      });
      const roomPresetRaw = document.getElementById("alarm-room-preset")?.value || "";
      try {
        await apiRequest("/api/admin/alarms", "POST", {
          alarm_time: document.getElementById("alarm-time")?.value || "07:00",
          station_id: Number(document.getElementById("alarm-station")?.value || "0"),
          label: document.getElementById("alarm-label")?.value || tx("Morgenradio", "Morning Radio"),
          target_volume: Number(document.getElementById("alarm-volume")?.value || "55"),
          fade_in_sec: Number(document.getElementById("alarm-fade")?.value || "45"),
          room_preset_id: roomPresetRaw ? Number(roomPresetRaw) : null,
          days_bitmask: bitmask,
        });
        await loadAdminOverview();
        showToast(tx("Vekkerklokke lagret.", "Alarm saved."));
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // Legg til podkast manuelt
    document.getElementById("custom-podcast-form")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const feedType = document.getElementById("pod-type")?.value || "rss";
      const srcVal = (document.getElementById("pod-source")?.value || "").trim();
      try {
        await apiRequest("/api/admin/podcasts", "POST", {
          title: document.getElementById("pod-title")?.value || "",
          feed_type: feedType,
          rss_url: feedType === "rss" ? srcVal : "",
          nrk_series_id: feedType === "nrk" ? srcVal : "",
          author: document.getElementById("pod-author")?.value || "",
          description: document.getElementById("pod-desc")?.value || "",
        });
        ev.target.reset();
        await loadAdminOverview();
        if (activeMainView === "podcasts") await loadPodcastsOverview();
        showToast(tx("Podkast lagt til!", "Podcast added!"));
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // Land- og radioregion-hendelser (forsidepille, smart forslag og Admin-velger)
    document.getElementById("open-country-settings-btn")?.addEventListener("click", async () => {
      if (isAdmin) {
        openModal("admin-modal");
        activateAdminTab("tab-stations");
        await loadAdminOverview();
      } else {
        openAdminToCountryTab = true;
        openModal("login-modal");
        document.getElementById("admin-pin-input")?.focus();
      }
    });

    document.getElementById("country-suggest-apply-btn")?.addEventListener("click", (ev) => {
      const code = ev.currentTarget.dataset.targetCountry || detectBrowserCountry();
      if (code) applyRadioCountryPack(code);
    });

    document.getElementById("country-suggest-dismiss-btn")?.addEventListener("click", () => {
      const det = detectBrowserCountry();
      if (det) {
        try {
          window.localStorage.setItem(`midio_dismiss_country_${det}`, "1");
        } catch (_e) {
          // Ignorer
        }
      }
      document.getElementById("country-suggest-banner")?.classList.add("hidden");
    });

    document.querySelectorAll(".quick-country-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const code = btn.getAttribute("data-quick-country") || "";
        const sel = document.getElementById("admin-country-select");
        if (sel && code) sel.value = code;
        if (code) applyRadioCountryPack(code);
      });
    });

    document.getElementById("admin-apply-country-btn")?.addEventListener("click", () => {
      const code = document.getElementById("admin-country-select")?.value || "";
      if (code) applyRadioCountryPack(code);
    });

    // Radio-Browser søk og import (med landvalg + globalt søk)
    document.getElementById("rb-search-form")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const q = document.getElementById("rb-query")?.value || "";
      const rbCountry = document.getElementById("rb-country-select")?.value || activeRadioCountry;
      const box = document.getElementById("rb-results");
      if (!box) return;
      clearChildren(box);
      box.appendChild(el("p", "text-xs text-zinc-400", tx("Søker i radiokanaler...", "Searching radio stations...")));
      try {
        const data = await apiRequest(`/api/admin/radiobrowser?country=${encodeURIComponent(rbCountry)}&q=${encodeURIComponent(q)}`);
        clearChildren(box);
        if (!data.results || !data.results.length) {
          box.appendChild(el("p", "text-xs text-zinc-500", tx("Ingen treff i Radio-Browser.", "No matches in Radio-Browser.")));
          return;
        }
        data.results.forEach((item) => {
          const row = el("div", "flex items-center justify-between gap-2 rounded-xl border border-zinc-800 bg-zinc-900 px-3 py-2");
          const info = el("div", "min-w-0 flex-1");
          info.appendChild(el("p", "truncate text-xs font-bold text-zinc-100", item.name));
          info.appendChild(el("p", "truncate text-[11px] text-zinc-400", `${item.region} • ${item.codec} ${item.bitrate} kbps`));
          const impBtn = el(
            "button",
            "shrink-0 rounded-lg bg-amber-500 px-3 py-1 text-xs font-extrabold text-zinc-950 hover:bg-amber-400",
            tx("Importer", "Import")
          );
          impBtn.type = "button";
          impBtn.addEventListener("click", async () => {
            impBtn.disabled = true;
            try {
              await apiRequest("/api/admin/stations", "POST", {
                name: item.name,
                stream_url: item.stream_url,
                category: "lokal",
                region: item.region,
                country_code: item.country_code || (rbCountry !== "ALL" ? rbCountry : activeRadioCountry),
                subtitle: item.subtitle,
                codec: item.codec,
                bitrate: item.bitrate,
                favicon_url: item.favicon_url,
                source: "radiobrowser",
              });
              impBtn.textContent = tx("Lagt til", "Added");
              await loadAdminOverview();
              showToast(
                tx(
                  `Importerte ${item.name} (oppdater forsiden for å vise i listen).`,
                  `Imported ${item.name} (reload page to show in main catalog).`
                )
              );
            } catch (err) {
              impBtn.disabled = false;
              showToast(err.message, true);
            }
          });
          row.appendChild(info);
          row.appendChild(impBtn);
          box.appendChild(row);
        });
      } catch (err) {
        clearChildren(box);
        showToast(err.message, true);
      }
    });

    // Manuell strømme-URL
    document.getElementById("custom-station-form")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      try {
        await apiRequest("/api/admin/stations", "POST", {
          name: document.getElementById("cust-name")?.value || "",
          stream_url: document.getElementById("cust-url")?.value || "",
          region: document.getElementById("cust-region")?.value || tx("Norge", "Norway"),
          category: document.getElementById("cust-category")?.value || "custom",
          source: "custom",
        });
        ev.target.reset();
        await loadAdminOverview();
        showToast(tx("Kanal lagt til! Oppdater siden for å se den i hovedlisten.", "Station added! Reload page to see it in the main list."));
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // HTTPS / Let's Encrypt DNS-API (Domeneshop.no, Cloudflare, Hetzner m.fl.)
    document.getElementById("tls-provider")?.addEventListener("change", () => {
      syncTlsProviderFields();
    });

    document.getElementById("btn-tls-test-dns")?.addEventListener("click", async () => {
      const btn = document.getElementById("btn-tls-test-dns");
      if (btn) btn.disabled = true;
      showProgressToast(tx("Tester DNS-API-tilkobling og sone...", "Testing DNS API credentials and zone..."));
      try {
        const res = await apiRequest("/api/admin/tls/config", "POST", collectTlsFormPayload(true));
        const tokInput = document.getElementById("tls-api-token");
        const secInput = document.getElementById("tls-api-secret");
        if (tokInput) tokInput.value = "";
        if (secInput) secInput.value = "";
        if (res.tls) renderAdminTls(res.tls);
        showToast(trB(res.test_message) || tx("DNS-API lagret og verifisert!", "DNS API saved and verified!"));
      } catch (err) {
        showToast(err.message, true);
      } finally {
        if (btn) btn.disabled = false;
      }
    });

    document.getElementById("tls-acme-form")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      tlsWasRunning = true;
      showProgressToast(tx("Starter Let's Encrypt DNS-01 sertifikatbestilling...", "Starting Let's Encrypt DNS-01 certificate request..."));
      try {
        const res = await apiRequest("/api/admin/tls/issue", "POST", collectTlsFormPayload(false));
        const tokInput = document.getElementById("tls-api-token");
        const secInput = document.getElementById("tls-api-secret");
        if (tokInput) tokInput.value = "";
        if (secInput) secInput.value = "";
        if (res.tls) renderAdminTls(res.tls);
        startTlsIssuancePolling();
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // Lagre Nettverkslås (wlan0 / bedriftsnett / alle) og valgfri separat Tilgangs-PIN
    document.getElementById("access-lock-form")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const modeSel = document.getElementById("access-lock-mode");
      const pinInput = document.getElementById("access-lock-pin-input");
      const payload = {
        mode: modeSel ? modeSel.value : "off",
      };
      const newAccessPin = (pinInput ? pinInput.value : "").trim();
      if (newAccessPin) {
        payload.access_pin = newAccessPin;
      }
      try {
        const res = await apiRequest("/api/admin/access-lock", "POST", payload);
        if (pinInput) pinInput.value = "";
        if (res.access_lock) renderAdminAccessLock(res.access_lock);
        showToast(tx("Nettverkslås er oppdatert!", "Network access lock updated!"));
      } catch (err) {
        showToast(err.message, true);
      }
    });

    document.getElementById("btn-clear-access-pin")?.addEventListener("click", async () => {
      const modeSel = document.getElementById("access-lock-mode");
      const pinInput = document.getElementById("access-lock-pin-input");
      try {
        const res = await apiRequest("/api/admin/access-lock", "POST", {
          mode: modeSel ? modeSel.value : "off",
          clear_access_pin: true,
        });
        if (pinInput) pinInput.value = "";
        if (res.access_lock) renderAdminAccessLock(res.access_lock);
        showToast(tx("Separat Tilgangs-PIN er fjernet (kun Admin-PIN aktiv).", "Separate Access PIN removed (Admin PIN only)."));
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // Bytt Admin-PIN
    document.getElementById("change-pin-form")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const input = document.getElementById("new-admin-pin");
      try {
        await apiRequest("/api/admin/pin", "POST", { new_pin: input ? input.value : "" });
        if (input) input.value = "";
        defaultPinWarning = false;
        document.getElementById("default-pin-alert")?.classList.add("hidden");
        showToast(tx("Ny Admin-PIN er lagret!", "New Admin PIN saved!"));
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // Systemoppdatering fra GitHub (Sjekk, Oppgrader nå, Nattlig auto-oppdatering)
    document.getElementById("btn-check-update")?.addEventListener("click", async (ev) => {
      const btn = ev.currentTarget;
      btn.disabled = true;
      showProgressToast(tx("Sjekker GitHub for nye versjoner...", "Checking GitHub for updates..."));
      try {
        const res = await apiRequest("/api/admin/update/status?check=1");
        btn.disabled = false;
        if (res.updater) {
          renderAdminUpdater(res.updater);
          showToast(
            res.updater.update_available
              ? tx(
                  `Ny versjon (${res.updater.latest_sha}) er klar til installasjon!`,
                  `New version (${res.updater.latest_sha}) is ready to install!`
                )
              : tx("Du kjører allerede nyeste versjon.", "You are already running the latest version.")
          );
        }
      } catch (err) {
        btn.disabled = false;
        showToast(err.message, true);
      }
    });

    document.getElementById("btn-run-update")?.addEventListener("click", async () => {
      if (
        !window.confirm(
          tx(
            "Vil du oppgradere Midio til siste versjon fra GitHub nå? (Tar ca. 30–90 sek. Favoritter, alarmer og innstillinger beholdes).",
            "Upgrade Midio to the latest version from GitHub now? (Takes ~30–90s. Favorites, alarms, and settings are preserved)."
          )
        )
      ) {
        return;
      }
      upgradeWasRunning = true;
      showProgressToast(tx("Starter systemoppgradering med automatisk Rollback-vern...", "Starting system upgrade with automatic Rollback protection..."));
      try {
        const res = await apiRequest("/api/admin/update/run", "POST", {});
        if (res.updater) {
          renderAdminUpdater(res.updater);
          if (res.updater.is_simulator) {
            showToast(trB(res.updater.progress?.message) || tx("Simulert i dev-modus.", "Simulated in dev mode."));
          } else {
            startUpgradePolling();
          }
        }
      } catch (err) {
        showToast(err.message, true);
      }
    });

    document.getElementById("upd-auto-cb")?.addEventListener("change", async (ev) => {
      const enabled = Boolean(ev.target.checked);
      try {
        const res = await apiRequest("/api/admin/update/config", "POST", { auto_update_enabled: enabled });
        if (res.updater) renderAdminUpdater(res.updater);
        showToast(
          enabled
            ? tx("Automatisk nattlig oppdatering (kl. 04:10) aktivert.", "Automatic nightly update (04:10 AM) enabled.")
            : tx("Automatisk nattlig oppdatering deaktivert.", "Automatic nightly update disabled.")
        );
      } catch (err) {
        ev.target.checked = !enabled;
        showToast(err.message, true);
      }
    });

    // TV / Video / Skjermdeling hendelser
    document.getElementById("tv-url-form")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const input = document.getElementById("tv-video-url");
      const url = (input?.value || "").trim();
      if (!url) return;
      const pinVal = (document.getElementById("tv-inline-pin-input")?.value || "").trim();
      try {
        const res = await apiRequest("/api/player/tv/play-url", "POST", { url, pin: pinVal });
        if (res.status) renderStatus(res.status);
        showToast(tx("Sender video til HDMI-TV...", "Sending video to HDMI TV..."));
      } catch (err) {
        if (err.status === 403) document.getElementById("tv-inline-pin-input")?.focus();
        showToast(err.message, true);
      }
    });

    document.getElementById("tv-btn-pause")?.addEventListener("click", async () => {
      try {
        const res = await apiRequest("/api/player/tv/control", "POST", { action: "toggle_pause" });
        if (res.status) renderStatus(res.status);
      } catch (err) {
        showToast(err.message, true);
      }
    });
    document.getElementById("tv-btn-back30")?.addEventListener("click", () => seekMedia(-30));
    document.getElementById("tv-btn-fwd30")?.addEventListener("click", () => seekMedia(30));
    document.getElementById("tv-btn-subs")?.addEventListener("click", async () => {
      try {
        await apiRequest("/api/player/tv/control", "POST", { action: "subtitles" });
        showToast(tx("Byttet undertekstspor på TV.", "Switched subtitle track on TV."));
      } catch (err) {
        showToast(err.message, true);
      }
    });
    document.getElementById("tv-btn-audio")?.addEventListener("click", async () => {
      try {
        await apiRequest("/api/player/tv/control", "POST", { action: "audio_track" });
        showToast(tx("Byttet lydspor på TV.", "Switched audio track on TV."));
      } catch (err) {
        showToast(err.message, true);
      }
    });

    document.getElementById("tv-toggle-uxplay")?.addEventListener("click", async (ev) => {
      const btn = ev.currentTarget;
      if (btn.disabled) return;
      const wantOn = btn.dataset.active !== "1";
      btn.disabled = true;
      clearChildren(btn);
      const wrap = el("span", "inline-flex items-center gap-1.5");
      wrap.appendChild(createSpinnerSvg("h-3.5 w-3.5 animate-spin text-amber-300"));
      wrap.appendChild(el("span", "", wantOn ? tx("Starter...", "Starting...") : tx("Stopper...", "Stopping...")));
      btn.appendChild(wrap);
      showProgressToast(wantOn ? tx("Starter AirPlay TV-mottaker...", "Starting AirPlay TV receiver...") : tx("Stopper AirPlay TV-mottaker...", "Stopping AirPlay TV receiver..."));
      try {
        const res = await apiRequest("/api/player/tv/receivers", "POST", { receiver: "uxplay", enabled: wantOn });
        btn.disabled = false;
        if (res.tv) renderTvStatus(res.tv);
        showToast(
          wantOn
            ? tx("AirPlay TV («Midio TV») er nå synlig for iPhone/iPad/Mac!", 'AirPlay TV ("Midio TV") is now visible to iPhone/iPad/Mac!')
            : tx("AirPlay TV deaktivert (frigjorde RAM).", "AirPlay TV disabled (freed RAM).")
        );
      } catch (err) {
        btn.disabled = false;
        btn.textContent = wantOn ? tx("Av", "Off") : tx("På", "On");
        showToast(err.message, true);
      }
    });

    document.getElementById("tv-mode-home-btn")?.addEventListener("click", () => {
      applyConferenceConfig({ mode: "home" });
    });
    document.getElementById("tv-mode-conf-btn")?.addEventListener("click", () => {
      applyConferenceConfig({ mode: "conference" });
    });
    document.getElementById("tv-hud-toggle-cb")?.addEventListener("change", (ev) => {
      applyConferenceConfig({ show_standby_hud: Boolean(ev.target.checked) });
    });
    document.getElementById("tv-rotate-pin-btn")?.addEventListener("click", () => {
      applyConferenceConfig({ rotate_pin_now: true });
    });
    document.getElementById("tv-room-name-form")?.addEventListener("submit", (ev) => {
      ev.preventDefault();
      const val = (document.getElementById("tv-room-name-input")?.value || "").trim();
      if (val.length >= 2) {
        applyConferenceConfig({ room_name: val });
      }
    });

    document.getElementById("tv-toggle-hotspot")?.addEventListener("click", (ev) => {
      const btn = ev.currentTarget;
      if (btn.disabled) return;
      const wantOn = btn.dataset.active !== "1";
      applyHotspotConfig({ enabled: wantOn });
    });

    document.getElementById("tv-hotspot-security")?.addEventListener("change", (ev) => {
      const isOpen = ev.target.value === "open";
      document.getElementById("tv-hotspot-pw-group")?.classList.toggle("hidden", isOpen);
    });

    document.getElementById("tv-hotspot-form")?.addEventListener("submit", (ev) => {
      ev.preventDefault();
      const ssid = (document.getElementById("tv-hotspot-ssid")?.value || "").trim();
      const securityType = (document.getElementById("tv-hotspot-security")?.value || "wpa_psk").trim();
      const password = (document.getElementById("tv-hotspot-password")?.value || "").trim();
      const isolateLan = Boolean(document.getElementById("tv-hotspot-isolate-cb")?.checked);
      const payload = { enabled: true, ssid, isolate_lan: isolateLan, security_type: securityType };
      if (securityType !== "open" && password) payload.password = password;
      applyHotspotConfig(payload);
    });

    document.getElementById("tv-hotspot-regen-btn")?.addEventListener("click", () => {
      applyHotspotConfig({ enabled: true, regenerate_password: true });
    });

    document.getElementById("tv-custom-texts-form")?.addEventListener("submit", (ev) => {
      ev.preventDefault();
      const texts = {};
      document.querySelectorAll("input[data-conf-text-key]").forEach((inp) => {
        const k = inp.getAttribute("data-conf-text-key");
        if (k) texts[k] = inp.value;
      });
      applyConferenceConfig({ texts });
    });

    document.getElementById("tv-texts-reset-btn")?.addEventListener("click", () => {
      applyConferenceConfig({ reset_texts: true });
    });

    document.getElementById("tv-toggle-ble")?.addEventListener("click", async (ev) => {
      const btn = ev.currentTarget;
      if (btn.disabled) return;
      const wantOn = btn.dataset.active !== "1";
      btn.disabled = true;
      try {
        const res = await apiRequest("/api/player/tv/receivers", "POST", { receiver: "ble", enabled: wantOn });
        btn.disabled = false;
        if (res.tv) renderTvStatus(res.tv);
        showToast(
          wantOn
            ? tx("Bluetooth LE nærhetsfyr aktivt for Mac & iPhone!", "Bluetooth LE proximity beacon active for Mac & iPhone!")
            : tx("Bluetooth LE nærhetsfyr deaktivert.", "Bluetooth LE proximity beacon disabled.")
        );
      } catch (err) {
        btn.disabled = false;
        if (err.status === 401) {
          applyConferenceConfig({ ble_proximity: wantOn });
          return;
        }
        showToast(err.message, true);
      }
    });

    document.getElementById("tv-toggle-mice")?.addEventListener("click", async (ev) => {
      const btn = ev.currentTarget;
      if (btn.disabled) return;
      const wantOn = btn.dataset.active !== "1";
      btn.disabled = true;
      try {
        const res = await apiRequest("/api/player/tv/receivers", "POST", { receiver: "mice", enabled: wantOn });
        btn.disabled = false;
        if (res.tv) renderTvStatus(res.tv);
        showToast(
          wantOn
            ? tx("Miracast / MS-MICE aktivt for Windows (Win+K) og Linux!", "Miracast / MS-MICE active for Windows (Win+K) and Linux!")
            : tx("Miracast / MS-MICE deaktivert.", "Miracast / MS-MICE disabled.")
        );
      } catch (err) {
        btn.disabled = false;
        if (err.status === 401) {
          applyConferenceConfig({ mice_enabled: wantOn });
          return;
        }
        showToast(err.message, true);
      }
    });

    document.getElementById("tv-toggle-dlna")?.addEventListener("click", async (ev) => {
      const btn = ev.currentTarget;
      if (btn.disabled) return;
      const wantOn = btn.dataset.active !== "1";
      btn.disabled = true;
      clearChildren(btn);
      const wrap = el("span", "inline-flex items-center gap-1.5");
      wrap.appendChild(createSpinnerSvg("h-3.5 w-3.5 animate-spin text-amber-300"));
      wrap.appendChild(el("span", "", wantOn ? tx("Starter...", "Starting...") : tx("Stopper...", "Stopping...")));
      btn.appendChild(wrap);
      showProgressToast(wantOn ? tx("Starter DLNA/UPnP-mottaker...", "Starting DLNA/UPnP receiver...") : tx("Stopper DLNA-mottaker...", "Stopping DLNA receiver..."));
      try {
        const res = await apiRequest("/api/player/tv/receivers", "POST", { receiver: "dlna", enabled: wantOn });
        btn.disabled = false;
        if (res.tv) renderTvStatus(res.tv);
        showToast(
          wantOn
            ? tx("DLNA/UPnP TV-mottaker aktiv for Android og Windows!", "DLNA/UPnP TV receiver active for Android and Windows!")
            : tx("DLNA-mottaker deaktivert.", "DLNA receiver disabled.")
        );
      } catch (err) {
        btn.disabled = false;
        btn.textContent = wantOn ? tx("Av", "Off") : tx("På", "On");
        showToast(err.message, true);
      }
    });

    document.getElementById("tv-start-screencast-btn")?.addEventListener("click", () => startBrowserScreencast());
    document.getElementById("tv-freeze-screencast-btn")?.addEventListener("click", () => toggleBrowserScreencastFreeze());
    document.getElementById("tv-stop-screencast-btn")?.addEventListener("click", () => stopBrowserScreencast(true));
    document.getElementById("tv-open-https-btn")?.addEventListener("click", () => {
      const httpsPort = window.location.port === "8080" ? ":8443" : "";
      window.location.href = `https://${window.location.hostname}${httpsPort}/#tv`;
    });

    if (window.location.hash === "#tv") {
      switchMainView("tv");
    } else if (window.location.hash === "#audiobooks") {
      switchMainView("audiobooks");
    }

    // Øyeblikkelig re-opptegning ved språkbytte (NO <-> EN) uten å avbryte pågående lyd/video
    window.addEventListener("midio:langchange", () => {
      const btnText = document.getElementById("admin-btn-text");
      if (btnText) {
        btnText.setAttribute("data-i18n", isAdmin ? "header_settings" : "header_admin");
        btnText.textContent = isAdmin ? tx("Innstillinger", "Settings") : tx("Admin", "Admin");
      }
      lastPresetsSignature = "";
      lastSpeakersSignature = "";
      syncCountryUiLabels();
      syncTlsProviderFields();
      evaluateCountrySuggestionBanner();
      updateBrowserAudioUi();
      if (lastKnownStatus) {
        renderStatus(lastKnownStatus);
      }
      syncScreencastUi();
      if (activeMainView === "podcasts") {
        loadPodcastsOverview();
        const epPanel = document.getElementById("podcast-episodes-panel");
        if (currentOpenPodcastFeedId > 0 && epPanel && !epPanel.classList.contains("hidden")) {
          openPodcastFeed(currentOpenPodcastFeedId);
        }
      } else if (activeMainView === "audiobooks") {
        loadAudiobooksOverview(false);
      } else if (activeMainView === "library") {
        loadLocalLibrary(document.getElementById("library-search")?.value?.trim() || "");
      } else if (activeMainView === "tv") {
        loadTvOverview();
      }
      renderListenContinueAudiobook();
      const adminModal = document.getElementById("admin-modal");
      if (adminModal && !adminModal.classList.contains("hidden") && isAdmin) {
        loadAdminOverview();
      }
    });

    // Synkroniser landetiketter og sjekk om nettleserens land/tidssone foreslår annet radioland
    syncCountryUiLabels();
    syncTlsProviderFields();
    evaluateCountrySuggestionBanner();
    bindMicSyncControls();
    bindExpansionPackageControls();
    bindSeventhGenerationControls();
    bindEighthGenerationControls();
    bindSpatialGlassControls();
    bindAudiobookControls();
    bindMoviesAndDvdControls();
    bindAppleHigHomeCustomizer();
    setTimeout(() => loadAudiobooksOverview(false), 950);
    setTimeout(() => loadMoviesOverview(false), 1250);
    setTimeout(() => loadFleetOverview(false), 1600);

    // Registrer lokal PWA Service Worker med updateViaCache: 'none' så iOS/Android alltid ser serverendringer øyeblikkelig
    if ("serviceWorker" in navigator && window.isSecureContext) {
      navigator.serviceWorker
        .register("/sw.js", { scope: "/", updateViaCache: "none" })
        .then((reg) => {
          reg.update().catch(() => {});
        })
        .catch(() => {});
    }

    // Start sanntids SSE-strøm + lett fallback-polling hvis SSE skulle miste kontakt
    const hideBootSplash = () => {
      if (window.MidioI18n?.dismissBootSplash) {
        window.MidioI18n.dismissBootSplash();
      } else {
        document.getElementById("midio-boot-splash")?.classList.add("is-hidden");
      }
    };
    Promise.resolve(refreshPlayerStatus(true)).finally(() => {
      window.requestAnimationFrame(() => setTimeout(hideBootSplash, 80));
    });
    setTimeout(hideBootSplash, 480);
    connectRealtimeSSE();
    setInterval(() => refreshPlayerStatus(false), 3500);
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) {
        refreshPlayerStatus(true);
        if (!sseHealthy) connectRealtimeSSE();
      }
    });
  });
})();

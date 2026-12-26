/* Midio Dedikert Veggpanel & Kiosk (/panel) – Spatial Glass, Dynamisk Cover-glød, Nattdemping, NRK Live & Analoge VU-metere */
(function () {
  "use strict";

  let csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute("content") || "";
  const rootEl = document.getElementById("wall-panel-root");
  let showAnalogVu = false;
  let manualNightDim = false;
  let lastTouchTs = Date.now();
  let curStatus = null;
  let lastPanelGlowSrc = "";
  let panelConnDegraded = false;
  let panelHadTransientFailure = false;
  let vuAnimL = -42;
  let vuAnimR = -42;
  let vuTargetL = -42;
  let vuTargetR = -42;
  let peakL = -42;
  let peakR = -42;

  function dismissBootSplash() {
    const sp = document.getElementById("midio-boot-splash");
    if (sp) {
      sp.classList.add("midio-boot-splash--hide");
      sp.classList.add("is-hidden");
    }
  }

  let toastTimer = null;
  function hidePanelErrorToast() {
    const banner = document.getElementById("toast-banner");
    if (!banner) return;
    if (banner.dataset.isError === "1" || banner.dataset.healBanner === "1") {
      banner.classList.add("hidden");
      banner.dataset.isError = "0";
      banner.dataset.healBanner = "0";
    }
  }

  function showPanelToast(msg, isError, isHeal = false) {
    const banner = document.getElementById("toast-banner");
    if (!banner || !msg) return;
    banner.textContent = msg;
    banner.dataset.isError = isError ? "1" : "0";
    banner.dataset.healBanner = isHeal ? "1" : "0";
    banner.className = isError
      ? "pointer-events-none fixed left-1/2 z-[75] w-max max-w-[calc(100vw-2rem)] -translate-x-1/2 rounded-full border border-rose-400/50 bg-zinc-950/95 px-4 py-2.5 text-center text-xs font-bold text-rose-100 shadow-2xl backdrop-blur-2xl sm:max-w-md sm:text-sm"
      : (isHeal
          ? "pointer-events-none fixed left-1/2 z-[75] w-max max-w-[calc(100vw-2rem)] -translate-x-1/2 rounded-full border border-sky-400/45 bg-zinc-950/95 px-4 py-2.5 text-center text-xs font-bold text-sky-100 shadow-2xl backdrop-blur-2xl sm:max-w-md sm:text-sm"
          : "pointer-events-none fixed left-1/2 z-[75] w-max max-w-[calc(100vw-2rem)] -translate-x-1/2 rounded-full border border-amber-400/45 bg-zinc-950/95 px-4 py-2.5 text-center text-xs font-bold text-zinc-50 shadow-2xl backdrop-blur-2xl sm:max-w-md sm:text-sm");
    clearTimeout(toastTimer);
    if (!isHeal) {
      toastTimer = setTimeout(() => banner.classList.add("hidden"), 2800);
    }
  }

  async function api(path, method, body, _retried = false) {
    const m = (method || "GET").toUpperCase();
    const ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
    const timer = ctrl ? setTimeout(() => ctrl.abort(), m === "GET" ? 9000 : 18000) : null;
    const opts = {
      method: m,
      cache: "no-store",
      credentials: "same-origin",
      headers: { Accept: "application/json", "X-CSRF-Token": csrfToken },
      signal: ctrl ? ctrl.signal : undefined,
    };
    if (body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    try {
      const resp = await fetch(path, opts);
      if (timer) clearTimeout(timer);
      const data = await resp.json().catch(() => null);
      if (data && typeof data.csrf_token === "string" && data.csrf_token) {
        csrfToken = data.csrf_token;
      }
      if (!_retried && m !== "GET" && (resp.status === 400 || resp.status === 403) && data && /csrf/i.test(String(data.error || ""))) {
        const stRefresh = await fetch("/api/player/status", { cache: "no-store", credentials: "same-origin" }).then((r) => r.json()).catch(() => null);
        if (stRefresh && stRefresh.csrf_token) {
          csrfToken = stRefresh.csrf_token;
          return api(path, m, body, true);
        }
      }
      if (resp.status >= 502 && resp.status <= 504) {
        if (!_retried && m === "GET") {
          await new Promise((r) => setTimeout(r, 450));
          return api(path, m, body, true);
        }
        panelConnDegraded = true;
        panelHadTransientFailure = true;
        return { ok: false, transient: true, error: "Gjenoppretter kontakt med Midio…" };
      }
      if (!data) {
        return { ok: false, transient: true, error: "Gjenoppretter kontakt med Midio…" };
      }
      if (panelConnDegraded && resp.ok && data.ok !== false) {
        panelConnDegraded = false;
        hidePanelErrorToast();
        if (panelHadTransientFailure) {
          panelHadTransientFailure = false;
          setTimeout(() => {
            refreshNrkGuide();
            refreshPanelAudiobookShortcut();
          }, 120);
        }
      }
      return data;
    } catch (_err) {
      if (timer) clearTimeout(timer);
      if (!_retried && m === "GET") {
        await new Promise((r) => setTimeout(r, 450));
        return api(path, m, body, true);
      }
      panelConnDegraded = true;
      panelHadTransientFailure = true;
      throw _err;
    }
  }

  async function playTileStation(tile) {
    if (!tile) return;
    const slug = (tile.dataset.stationSlug || "").trim();
    const sid = Number(tile.dataset.stationId || 0);
    const stationTitle = tile.querySelector("p")?.textContent?.trim() || "radio";
    tile.classList.add("opacity-75");
    try {
      const r = await api("/api/player/play", "POST", { slug, station_id: sid });
      if (r && r.ok !== false) {
        if (r.status) renderStatus(r.status);
        showPanelToast(`Spiller ${stationTitle}`);
      } else {
        showPanelToast((r && r.error) || "Kunne ikke starte radiokanal.", true);
      }
    } catch (_e) {
      showPanelToast("Nettverksfeil ved start av radiokanal.", true);
    } finally {
      tile.classList.remove("opacity-75");
    }
  }

  function applyPanelAmbientGlow(imgEl) {
    const root = document.documentElement;
    if (!root) return;
    const setVars = (r1, g1, b1, r2, g2, b2) => {
      const cl = (v) => Math.max(26, Math.min(212, Math.round(Number(v) || 0)));
      root.style.setProperty("--glow-r1", String(cl(r1)));
      root.style.setProperty("--glow-g1", String(cl(g1)));
      root.style.setProperty("--glow-b1", String(cl(b1)));
      root.style.setProperty("--glow-r2", String(cl(r2)));
      root.style.setProperty("--glow-g2", String(cl(g2)));
      root.style.setProperty("--glow-b2", String(cl(b2)));
    };
    try {
      if (imgEl && imgEl.complete && imgEl.naturalWidth > 0) {
        const cv = document.createElement("canvas");
        cv.width = 16;
        cv.height = 16;
        const ctx = cv.getContext("2d", { willReadFrequently: true });
        if (ctx) {
          ctx.drawImage(imgEl, 0, 0, 16, 16);
          const d = ctx.getImageData(0, 0, 16, 16).data;
          let best = null;
          let bestScore = -1;
          let sr = 0;
          let sg = 0;
          let sb = 0;
          let cnt = 0;
          for (let i = 0; i < d.length; i += 4) {
            if (d[i + 3] < 140) continue;
            const r = d[i];
            const g = d[i + 1];
            const b = d[i + 2];
            const lum = 0.299 * r + 0.587 * g + 0.114 * b;
            if (lum < 22 || lum > 240) continue;
            const maxC = Math.max(r, g, b);
            const sat = maxC === 0 ? 0 : (maxC - Math.min(r, g, b)) / maxC;
            const sc = sat * 1.45 + (1 - Math.abs(lum - 128) / 128) * 0.45;
            if (sc > bestScore) {
              bestScore = sc;
              best = [r, g, b];
            }
            sr += r;
            sg += g;
            sb += b;
            cnt += 1;
          }
          if (best && cnt > 0) {
            setVars(best[0], best[1], best[2], sr / cnt, sg / cnt, sb / cnt);
            return;
          }
        }
      }
    } catch (_e) {}
    setVars(162, 42, 38, 204, 112, 36);
  }

  function updateClockAndNightDim() {
    const now = new Date();
    const hh = String(now.getHours()).padStart(2, "0");
    const mm = String(now.getMinutes()).padStart(2, "0");
    const clockEl = document.getElementById("panel-clock");
    if (clockEl) clockEl.textContent = `${hh}:${mm}`;

    const dateEl = document.getElementById("panel-date");
    if (dateEl) {
      const lang = document.body?.dataset?.lang === "en" ? "en-GB" : "nb-NO";
      const devName = rootEl?.dataset?.deviceName || "Midio";
      try {
        const dayStr = now.toLocaleDateString(lang, {
          weekday: "long",
          day: "numeric",
          month: "short",
        });
        dateEl.textContent = `${dayStr} · ${devName}`;
      } catch (_e) {
        dateEl.textContent = devName;
      }
    }

    const mins = now.getHours() * 60 + now.getMinutes();
    const isNightHour = mins >= (22 * 60 + 30) || mins < (6 * 60 + 30);
    const idleMs = Date.now() - lastTouchTs;
    const shouldDim = manualNightDim || (isNightHour && idleMs > 60000) || idleMs > 240000;
    if (rootEl) {
      rootEl.classList.toggle("panel-night-dim", shouldDim);
      rootEl.classList.toggle("panel-awake", !shouldDim);
    }
    const nightBtn = document.getElementById("panel-night-toggle");
    if (nightBtn) {
      nightBtn.classList.toggle("border-indigo-400/50", manualNightDim);
      nightBtn.classList.toggle("bg-indigo-500/20", manualNightDim);
    }
  }

  function vuDbToAngleRad(db) {
    const v = Math.max(-42, Math.min(3.2, db));
    let deg;
    if (v <= -20) deg = -46 + ((v + 42) / 22) * 14;
    else if (v <= -3) deg = -32 + ((v + 20) / 17) * 40;
    else if (v <= 0) deg = 8 + ((v + 3) / 3) * 16;
    else deg = 24 + (v / 3.2) * 20;
    return ((deg - 90) * Math.PI) / 180;
  }

  function drawSingleVuDial(ctx, x, y, w, h, label, vuDb, pkDb) {
    const grad = ctx.createRadialGradient(x + w * 0.5, y + h * 0.4, 15, x + w * 0.5, y + h * 0.5, w * 0.65);
    grad.addColorStop(0, "#fef3c7");
    grad.addColorStop(0.65, "#fde68a");
    grad.addColorStop(1, "#d97706");

    ctx.save();
    ctx.beginPath();
    ctx.roundRect(x, y, w, h, 16);
    ctx.fillStyle = grad;
    ctx.fill();
    ctx.clip();

    const cx = x + w / 2;
    const cy = y + h + 22;
    const rScale = h * 0.94;

    ctx.beginPath();
    ctx.arc(cx, cy, rScale, vuDbToAngleRad(-42), vuDbToAngleRad(0));
    ctx.strokeStyle = "#292524";
    ctx.lineWidth = 2.4;
    ctx.stroke();

    ctx.beginPath();
    ctx.arc(cx, cy, rScale, vuDbToAngleRad(0), vuDbToAngleRad(3.2));
    ctx.strokeStyle = "#dc2626";
    ctx.lineWidth = 5;
    ctx.stroke();

    const marks = [[-20, "-20"], [-10, "-10"], [-7, "-7"], [-5, "-5"], [-3, "-3"], [0, "0"], [3, "+3"]];
    ctx.font = "bold 12px monospace";
    ctx.textAlign = "center";
    marks.forEach(([dbVal, txt]) => {
      const a = vuDbToAngleRad(dbVal);
      const col = dbVal > 0 ? "#dc2626" : "#292524";
      ctx.beginPath();
      ctx.moveTo(cx + (rScale - 13) * Math.cos(a), cy + (rScale - 13) * Math.sin(a));
      ctx.lineTo(cx + (rScale + 2) * Math.cos(a), cy + (rScale + 2) * Math.sin(a));
      ctx.strokeStyle = col;
      ctx.lineWidth = 2.2;
      ctx.stroke();
      ctx.fillStyle = col;
      ctx.fillText(txt, cx + (rScale - 27) * Math.cos(a), cy + (rScale - 27) * Math.sin(a) + 4);
    });

    ctx.fillStyle = "#44403c";
    ctx.font = "900 22px serif";
    ctx.fillText("VU", cx, y + h * 0.62);
    ctx.font = "bold 12px monospace";
    ctx.textAlign = "left";
    ctx.fillText(label, x + 16, y + 24);

    ctx.beginPath();
    ctx.arc(x + w - 22, y + 20, 6, 0, Math.PI * 2);
    ctx.fillStyle = pkDb >= -0.4 ? "#ef4444" : "#451a1a";
    ctx.fill();

    const na = vuDbToAngleRad(vuDb);
    const nr = h * 0.9;
    ctx.beginPath();
    ctx.moveTo(cx, cy);
    ctx.lineTo(cx + nr * Math.cos(na), cy + nr * Math.sin(na));
    ctx.strokeStyle = "#1c1917";
    ctx.lineWidth = 3;
    ctx.lineCap = "round";
    ctx.stroke();

    ctx.beginPath();
    ctx.arc(cx, y + h + 6, 22, 0, Math.PI * 2);
    ctx.fillStyle = "#18181b";
    ctx.fill();
    ctx.restore();
  }

  let vuRafId = 0;
  function animateVuLoop() {
    if (!showAnalogVu) {
      vuRafId = 0;
      return;
    }
    vuAnimL += (vuTargetL - vuAnimL) * 0.28;
    vuAnimR += (vuTargetR - vuAnimR) * 0.28;
    const cv = document.getElementById("panel-vu-canvas");
    if (cv) {
      const ctx = cv.getContext("2d");
      ctx.clearRect(0, 0, cv.width, cv.height);
      ctx.fillStyle = "#090b11";
      ctx.fillRect(0, 0, cv.width, cv.height);
      drawSingleVuDial(ctx, 18, 18, 294, 364, "LEFT CH", vuAnimL, peakL);
      drawSingleVuDial(ctx, 328, 18, 294, 364, "RIGHT CH", vuAnimR, peakR);
    }
    vuRafId = requestAnimationFrame(animateVuLoop);
  }

  function renderStatus(st) {
    if (!st) return;
    if (st.ui_build_id && window.MidioI18n && typeof window.MidioI18n.checkBuildId === "function") {
      if (window.MidioI18n.checkBuildId(st.ui_build_id)) return;
    }
    curStatus = st;
    if (
      st.ui_theme &&
      st.ui_theme !== document.documentElement.dataset.theme &&
      Date.now() - lastPanelThemePickTs > 3500
    ) {
      syncPanelThemeUi(st.ui_theme);
      document.cookie = `midio_theme=${encodeURIComponent(st.ui_theme)}; path=/; max-age=31536000; SameSite=Lax`;
    }
    const playing = Boolean(st.playing);
    const ssInfo = (st.atmosphere && st.atmosphere.soundscape) || {};
    const ssOnly = !playing && Boolean(ssInfo.active);
    const anyAudio = playing || ssOnly;
    const rawSrc = (st.source || "idle").toLowerCase();
    const src = rawSrc === "audiobook" ? "LYDBOK" : rawSrc.toUpperCase();
    const tr = st.track || {};
    const station = st.station || {};

    const srcText = document.getElementById("panel-source-text") || document.getElementById("panel-source-badge");
    const srcDot = document.getElementById("panel-source-dot");
    if (srcText) srcText.textContent = playing ? src : (ssOnly ? "ATMOSFÆRE" : "KLAR");
    if (srcDot) {
      srcDot.className = anyAudio
        ? "h-1.5 w-1.5 rounded-full bg-emerald-400 shadow-[0_0_8px_rgba(52,211,153,0.9)]"
        : "h-1.5 w-1.5 rounded-full bg-zinc-400";
    }

    const titleEl = document.getElementById("panel-track-title");
    const artistEl = document.getElementById("panel-track-artist");
    if (titleEl) {
      titleEl.textContent = playing
        ? (tr.title || station.name || "Spiller nå")
        : (ssOnly ? (ssInfo.label || "Nordisk Lydlandskap") : "Klar til avspilling");
    }
    if (artistEl) {
      artistEl.textContent = playing
        ? (tr.artist || station.subtitle || station.name || "")
        : (ssOnly ? "Nordisk Lydlandskap • Trykk Stopp for å skru av" : "Velg en favorittkanal eller kilde");
    }

    const artImg = document.getElementById("panel-artwork-img");
    const artBackdrop = document.getElementById("panel-artwork-backdrop");
    if (artImg) {
      const artFileUrl = tr.artwork_file
        ? (String(tr.artwork_file).startsWith("/") && !String(tr.artwork_file).startsWith("/run/")
            ? tr.artwork_file
            : `/artwork/current?v=${encodeURIComponent(String(tr.artwork_file))}`)
        : "";
      const nextSrc = tr.live_artwork_url || artFileUrl || (station.logo_filename ? `/logos/${encodeURIComponent(station.logo_filename)}` : "/static/icons/icon-512.png?v=7.9");
      if (artImg.getAttribute("src") !== nextSrc) {
        artImg.setAttribute("src", nextSrc);
        if (artBackdrop) artBackdrop.setAttribute("src", nextSrc);
      }
      if (nextSrc !== lastPanelGlowSrc) {
        lastPanelGlowSrc = nextSrc;
        if (!playing) {
          applyPanelAmbientGlow(null);
        } else if (artImg.complete) {
          applyPanelAmbientGlow(artImg);
        } else {
          artImg.addEventListener("load", () => applyPanelAmbientGlow(artImg), { once: true });
        }
      }
    }

    const playBtn = document.getElementById("panel-play-stop-btn");
    const playLbl = document.getElementById("panel-play-stop-label");
    const icPlay = document.getElementById("panel-icon-play");
    const icStop = document.getElementById("panel-icon-stop");
    if (playLbl) playLbl.textContent = anyAudio ? "Stopp avspilling" : "Spill favoritt";
    if (icPlay) icPlay.classList.toggle("hidden", anyAudio);
    if (icStop) icStop.classList.toggle("hidden", !anyAudio);
    if (playBtn) {
      playBtn.className = anyAudio
        ? "flex h-12 flex-1 items-center justify-center gap-2.5 rounded-full border border-rose-400/45 bg-rose-500/20 px-5 text-sm font-extrabold text-rose-100 shadow-lg backdrop-blur-md transition hover:bg-rose-500/30 active:scale-[0.98] sm:text-base"
        : "flex h-12 flex-1 items-center justify-center gap-2.5 rounded-full bg-gradient-to-r from-amber-400 to-amber-500 px-5 text-sm font-black text-zinc-950 shadow-lg transition hover:brightness-105 active:scale-[0.98] sm:text-base";
    }

    const muted = Boolean(st.muted);
    document.getElementById("panel-icon-unmuted")?.classList.toggle("hidden", muted);
    document.getElementById("panel-icon-muted")?.classList.toggle("hidden", !muted);

    const volSlider = document.getElementById("panel-vol-slider");
    const volVal = document.getElementById("panel-vol-value");
    if (volSlider && document.activeElement !== volSlider) {
      volSlider.value = String(st.volume ?? 55);
    }
    if (volVal) volVal.textContent = muted ? "DEMPET" : `${st.volume ?? 55}%`;

    const nrkBtn = document.getElementById("panel-nrk-restart-btn");
    if (nrkBtn) {
      const isNrkRadio = playing && st.source === "radio" && Boolean(station.nrk_channel_id || station.category === "nrk");
      nrkBtn.classList.toggle("hidden", !isNrkRadio);
    }

    const cdBtn = document.getElementById("panel-cd-btn");
    const cdLbl = document.getElementById("panel-cd-btn-label");
    const usbCd = st.usb_cd;
    if (cdBtn) {
      const hasDisc = Boolean(usbCd && usbCd.disc_present && usbCd.disc);
      cdBtn.classList.toggle("hidden", !hasDisc);
      cdBtn.classList.toggle("inline-flex", hasDisc);
      if (hasDisc && cdLbl) {
        const resTrack = usbCd.resume && Number(usbCd.resume.track_num) >= 1 && !usbCd.playing;
        cdBtn.dataset.resume = resTrack ? "1" : "0";
        cdLbl.textContent = resTrack
          ? `Fortsett CD (Spor ${usbCd.resume.track_num})`
          : `Spill CD: ${usbCd.disc.album || "Lyd-CD"}`;
      }
    }

    const lineinBtn = document.getElementById("panel-linein-btn");
    if (lineinBtn) {
      const hasLineIn = Boolean(st.line_in && st.line_in.available);
      lineinBtn.classList.toggle("hidden", !hasLineIn);
    }

    const fleetGroupBtn = document.getElementById("panel-fleet-group-btn");
    if (fleetGroupBtn) {
      const peerCount = Array.isArray(st.fleet?.peers) ? st.fleet.peers.length : 0;
      fleetGroupBtn.classList.toggle("hidden", peerCount === 0);
    }

    renderPanelQuickRooms(Array.isArray(st.airplay_speakers) ? st.airplay_speakers : []);
    renderPanelLiveWidgets(st.tv && st.tv.widgets ? st.tv.widgets : null);

    document.querySelectorAll(".panel-station-tile").forEach((tile) => {
      const active = playing && st.source === "radio" && String(station.id) === tile.dataset.stationId;
      tile.classList.toggle("border-amber-400/55", active);
      tile.classList.toggle("bg-amber-500/15", active);
      tile.classList.toggle("shadow-[0_0_24px_rgba(245,158,11,0.16)]", active);
      tile.classList.toggle("border-white/[0.07]", !active);
      tile.classList.toggle("bg-white/[0.04]", !active);
    });

    renderPanelIntercomBanner(st.announcement_banner || null);
    renderPanelAtmosphereCanvas(st.atmosphere || null);
  }

  let lastPanelRoomsSig = "";
  let pendingRoomId = "";

  function renderPanelQuickRooms(speakers) {
    const wrap = document.getElementById("panel-rooms-quick");
    if (!wrap) return;
    if (!speakers || speakers.length === 0) {
      wrap.classList.add("hidden");
      wrap.classList.remove("flex");
      lastPanelRoomsSig = "";
      return;
    }
    const sig = speakers.map((s) => `${s.id}:${s.selected ? 1 : 0}:${s.volume ?? ""}:${pendingRoomId === s.id ? "p" : ""}`).join("|");
    if (sig === lastPanelRoomsSig) return;
    lastPanelRoomsSig = sig;
    while (wrap.firstChild) wrap.removeChild(wrap.firstChild);
    wrap.classList.remove("hidden");
    wrap.classList.add("flex");

    speakers.forEach((sp) => {
      const active = Boolean(sp.selected);
      const busy = pendingRoomId === sp.id;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.disabled = busy;
      btn.className = active
        ? "inline-flex items-center gap-1.5 rounded-full border border-amber-400/45 bg-amber-500/20 px-3 py-1.5 text-xs font-extrabold text-amber-100 transition hover:bg-amber-500/30 active:scale-95"
        : "inline-flex items-center gap-1.5 rounded-full border border-white/10 bg-white/[0.05] px-3 py-1.5 text-xs font-bold text-zinc-300 transition hover:bg-white/12 active:scale-95";
      const dot = document.createElement("span");
      dot.className = active
        ? "h-2 w-2 rounded-full bg-emerald-400 shadow-[0_0_6px_rgba(52,211,153,0.9)]"
        : "h-2 w-2 rounded-full bg-zinc-500";
      const lbl = document.createElement("span");
      lbl.textContent = active && sp.volume != null ? `${sp.name || sp.id} (${sp.volume}%)` : (sp.name || sp.id);
      btn.appendChild(dot);
      btn.appendChild(lbl);
      btn.addEventListener("click", async () => {
        if (pendingRoomId) return;
        pendingRoomId = sp.id;
        lastPanelRoomsSig = "";
        renderPanelQuickRooms(speakers);
        try {
          const r = await api("/api/player/speakers", "POST", { speaker_id: sp.id, selected: !active });
          pendingRoomId = "";
          lastPanelRoomsSig = "";
          if (r && r.status) renderStatus(r.status);
        } catch (_e) {
          pendingRoomId = "";
          lastPanelRoomsSig = "";
          showPanelToast("Kunne ikke endre rom", true);
        }
      });
      wrap.appendChild(btn);
    });
  }

  function renderPanelLiveWidgets(widgets) {
    if (!widgets || typeof widgets !== "object") return;
    const strip = document.getElementById("panel-widgets-strip");
    const wPill = document.getElementById("panel-weather-pill");
    const wTemp = document.getElementById("panel-weather-temp");
    const wSub = document.getElementById("panel-weather-sub");
    const cPill = document.getElementById("panel-cal-pill");
    const cBadge = document.getElementById("panel-cal-badge");
    const cHead = document.getElementById("panel-cal-headline");

    const hasW = Boolean(widgets.weather && widgets.weather.temp_c != null);
    const hasC = Boolean(widgets.calendar && widgets.calendar.headline);
    if (strip) strip.classList.toggle("hidden", !hasW && !hasC);
    if (wPill) wPill.classList.toggle("hidden", !hasW);
    if (hasW) {
      if (wTemp) wTemp.textContent = `${Math.round(Number(widgets.weather.temp_c))}°C · ${widgets.weather.place || ""}`;
      if (wSub) wSub.textContent = widgets.weather.summary ? `· ${widgets.weather.summary}` : "";
    }
    if (cPill) cPill.classList.toggle("hidden", !hasC);
    if (hasC) {
      if (cBadge) cBadge.textContent = widgets.calendar.badge || "";
      if (cHead) cHead.textContent = widgets.calendar.headline || "";
    }
  }

  let dismissedPanelBannerId = "";

  function renderPanelIntercomBanner(banner) {
    const box = document.getElementById("panel-intercom-banner");
    if (!box) return;
    if (!banner || !banner.message || banner.id === dismissedPanelBannerId) {
      box.classList.add("hidden");
      box.classList.remove("flex");
      return;
    }
    const tEl = document.getElementById("panel-intercom-banner-title");
    const mEl = document.getElementById("panel-intercom-banner-msg");
    if (tEl) tEl.textContent = banner.title || "HUS-INTERCOM";
    if (mEl) mEl.textContent = banner.message;
    box.dataset.bannerId = banner.id || "";
    box.classList.remove("hidden");
    box.classList.add("flex");
  }

  function renderPanelAtmosphereCanvas(atm) {
    const cv = document.getElementById("panel-atmosphere-canvas");
    if (!cv || !cv.getContext || !atm || !Array.isArray(atm.palette)) return;
    const ctx = cv.getContext("2d");
    const w = cv.width;
    const h = cv.height;
    const pal = atm.palette;
    const bass = Number(atm.bass_energy || 0);
    const rad = Math.round(w * (0.55 + bass * 0.25));
    ctx.clearRect(0, 0, w, h);
    const g1 = ctx.createRadialGradient(w * 0.2, h * 0.25, 6, w * 0.2, h * 0.25, rad);
    g1.addColorStop(0, pal[0] || "#f59e0b");
    g1.addColorStop(1, "rgba(0,0,0,0)");
    ctx.fillStyle = g1;
    ctx.fillRect(0, 0, w, h);
    const g2 = ctx.createRadialGradient(w * 0.82, h * 0.78, 6, w * 0.82, h * 0.78, rad);
    g2.addColorStop(0, pal[2] || "#38bdf8");
    g2.addColorStop(1, "rgba(0,0,0,0)");
    ctx.fillStyle = g2;
    ctx.fillRect(0, 0, w, h);
  }

  async function pollVizFast() {
    if (showAnalogVu && curStatus && curStatus.playing) {
      try {
        const vz = await api("/api/player/viz");
        if (vz && vz.ok && vz.viz) {
          vuTargetL = Number(vz.viz.vu_l_db ?? -42);
          vuTargetR = Number(vz.viz.vu_r_db ?? -42);
          peakL = Number(vz.viz.peak_l_db ?? -42);
          peakR = Number(vz.viz.peak_r_db ?? -42);
        }
      } catch (_e) {}
    } else {
      vuTargetL = -42;
      vuTargetR = -42;
      peakL = -42;
      peakR = -42;
    }
  }

  async function pollStatusAndViz() {
    try {
      const data = await api("/api/player/status");
      if (data && data.status) {
        hidePanelErrorToast();
        renderStatus(data.status);
      }
    } catch (_e) {
      showPanelToast("Gjenoppretter kontakt med Midio…", false, true);
    }
  }

  window.addEventListener("online", () => {
    pollStatusAndViz();
    refreshNrkGuide();
    refreshPanelAudiobookShortcut();
  });
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) {
      pollStatusAndViz();
      refreshNrkGuide();
      refreshPanelAudiobookShortcut();
    }
  });

  async function refreshNrkGuide() {
    try {
      const res = await api("/api/player/nrk/guide");
      if (!res || !res.ok || !res.programs) return;
      document.querySelectorAll(".panel-station-tile").forEach((tile) => {
        const ch = (tile.dataset.nrkChannel || "").trim().toLowerCase();
        if (!ch) return;
        const info = res.programs[ch] || (ch.startsWith("p1_") ? res.programs.p1 : null);
        if (!info) return;
        const progEl = tile.querySelector(".panel-nrk-prog");
        const metaWrap = tile.querySelector(".panel-nrk-meta");
        const timeEl = tile.querySelector(".panel-nrk-time");
        const barEl = tile.querySelector(".panel-nrk-bar");
        if (progEl && info.program_title) progEl.textContent = info.program_title;
        if (metaWrap) metaWrap.classList.remove("hidden");
        if (timeEl) timeEl.textContent = info.time_span || "DIREKTE";
        if (barEl) barEl.setAttribute("width", String(info.progress_pct || 0));
      });
    } catch (_e) {}
  }

  document.addEventListener("pointerdown", () => {
    lastTouchTs = Date.now();
    if (!manualNightDim && rootEl) {
      rootEl.classList.remove("panel-night-dim");
      rootEl.classList.add("panel-awake");
    }
  });

  const PANEL_THEMES = [
    { id: "spatial", short: "Spatial", name: "Spatial Glass & Cover Glow", color: "#09080b" },
    { id: "nordic", short: "Nordic", name: "Nordic Editorial", color: "#0d0e11" },
    { id: "hifi", short: "Hi-Fi Rack", name: "Hi-Fi Studio Rack", color: "#08090c" },
    { id: "roon", short: "Roon", name: "Roon Editorial Magazine", color: "#f5f2eb" },
    { id: "bento", short: "Bento-Hub", name: "Familie Bento-Hub", color: "#0a0e17" },
  ];

  function syncPanelThemeUi(themeId) {
    const found = PANEL_THEMES.find((t) => t.id === themeId) || PANEL_THEMES[0];
    document.documentElement.dataset.theme = found.id;
    const lbl = document.getElementById("panel-theme-label");
    if (lbl) lbl.textContent = found.short;
    const meta = document.getElementById("meta-theme-color");
    if (meta) meta.setAttribute("content", found.color);
    return found;
  }

  let lastPanelThemePickTs = 0;

  document.getElementById("panel-theme-btn")?.addEventListener("click", () => {
    const curId = document.documentElement.dataset.theme || "spatial";
    const curIdx = Math.max(0, PANEL_THEMES.findIndex((t) => t.id === curId));
    const next = PANEL_THEMES[(curIdx + 1) % PANEL_THEMES.length];
    lastPanelThemePickTs = Date.now();
    syncPanelThemeUi(next.id);
    document.cookie = `midio_theme=${encodeURIComponent(next.id)}; path=/; max-age=31536000; SameSite=Lax`;
    api("/api/player/theme", "POST", { theme: next.id }).catch(() => {});
    showPanelToast(`Tema: ${next.name}`);
  });

  document.getElementById("panel-night-toggle")?.addEventListener("click", () => {
    manualNightDim = !manualNightDim;
    updateClockAndNightDim();
  });

  document.getElementById("panel-viz-stage")?.addEventListener("click", () => {
    showAnalogVu = !showAnalogVu;
    document.getElementById("panel-artwork-wrap")?.classList.toggle("hidden", showAnalogVu);
    document.getElementById("panel-artwork-backdrop")?.classList.toggle("hidden", showAnalogVu);
    document.getElementById("panel-vu-canvas")?.classList.toggle("hidden", !showAnalogVu);
    const badgeTxt = document.getElementById("panel-viz-badge-text");
    if (badgeTxt) badgeTxt.textContent = showAnalogVu ? "Omslag" : "VU";
    if (showAnalogVu && !vuRafId) {
      vuRafId = requestAnimationFrame(animateVuLoop);
    }
  });

  document.getElementById("panel-play-stop-btn")?.addEventListener("click", async () => {
    const ssActive = Boolean(curStatus && curStatus.atmosphere && curStatus.atmosphere.soundscape && curStatus.atmosphere.soundscape.active);
    if (curStatus && (curStatus.playing || ssActive)) {
      const r = await api("/api/player/stop", "POST", {});
      if (r && r.status) renderStatus(r.status);
    } else {
      const firstTile = document.querySelector(".panel-station-tile");
      if (firstTile) {
        await playTileStation(firstTile);
      }
    }
  });

  document.getElementById("panel-mute-btn")?.addEventListener("click", async () => {
    const nextMuted = !(curStatus && curStatus.muted);
    await api("/api/player/volume", "POST", { muted: nextMuted });
    pollStatusAndViz();
  });

  let volTimer = null;
  function setPanelVolume(v) {
    const clamped = Math.max(0, Math.min(100, Math.round(v)));
    const slider = document.getElementById("panel-vol-slider");
    const lbl = document.getElementById("panel-vol-value");
    if (slider) slider.value = String(clamped);
    if (lbl) lbl.textContent = `${clamped}%`;
    if (volTimer) clearTimeout(volTimer);
    volTimer = setTimeout(() => {
      api("/api/player/volume", "POST", { volume: clamped, muted: false });
    }, 90);
  }

  document.getElementById("panel-vol-slider")?.addEventListener("input", (ev) => {
    setPanelVolume(Number(ev.target.value));
  });
  document.getElementById("panel-vol-down")?.addEventListener("click", () => {
    const cur = Number(document.getElementById("panel-vol-slider")?.value || 55);
    setPanelVolume(cur - 5);
  });
  document.getElementById("panel-vol-up")?.addEventListener("click", () => {
    const cur = Number(document.getElementById("panel-vol-slider")?.value || 55);
    setPanelVolume(cur + 5);
  });

  document.getElementById("panel-nrk-restart-btn")?.addEventListener("click", async () => {
    const st = curStatus && curStatus.station;
    const r = await api("/api/player/nrk/restart", "POST", { station_id: st ? st.id : null });
    if (r && r.status) renderStatus(r.status);
  });

  document.querySelectorAll(".panel-station-tile").forEach((tile) => {
    tile.addEventListener("click", () => {
      playTileStation(tile);
    });
  });

  document.querySelectorAll(".panel-preset-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const pid = Number(btn.dataset.presetId);
      const r = await api("/api/player/presets/apply", "POST", { preset_id: pid });
      if (r && r.status) renderStatus(r.status);
    });
  });

  document.getElementById("panel-cd-btn")?.addEventListener("click", async (ev) => {
    const useResume = ev.currentTarget?.dataset.resume === "1";
    const r = await api("/api/player/cd/play", "POST", useResume ? { resume: true } : { track_num: 1 });
    if (r && r.status) renderStatus(r.status);
  });

  let panelResumeBookId = "";
  async function refreshPanelAudiobookShortcut() {
    const abBtn = document.getElementById("panel-audiobook-btn");
    const abLbl = document.getElementById("panel-audiobook-btn-label");
    if (!abBtn) return;
    try {
      let profId = "felles";
      try {
        profId = window.localStorage.getItem("midio_ab_profile") || "felles";
      } catch (_e) {}
      const res = await api(`/api/player/audiobooks?profile=${encodeURIComponent(profId)}`);
      const top = res && Array.isArray(res.continue_listening) && res.continue_listening.length ? res.continue_listening[0] : null;
      if (top && top.book_uid) {
        panelResumeBookId = top.book_uid;
        if (abLbl) abLbl.textContent = `📖 ${top.title}`;
        abBtn.classList.remove("hidden");
        abBtn.classList.add("inline-flex");
      } else {
        panelResumeBookId = "";
        abBtn.classList.add("hidden");
        abBtn.classList.remove("inline-flex");
      }
    } catch (_e) {}
  }

  document.getElementById("panel-audiobook-btn")?.addEventListener("click", async () => {
    if (!panelResumeBookId) return;
    let profId = "felles";
    try {
      profId = window.localStorage.getItem("midio_ab_profile") || "felles";
    } catch (_e) {}
    const r = await api("/api/player/audiobooks/play", "POST", {
      book_uid: panelResumeBookId,
      profile: profId,
    });
    if (r && r.ok !== false) {
      if (r.status) renderStatus(r.status);
      showPanelToast("Fortsetter lydbok");
    } else {
      showPanelToast((r && r.error) || "Kunne ikke starte lydbok.", true);
    }
  });

  document.getElementById("panel-fleet-group-btn")?.addEventListener("click", async () => {
    const r = await api("/api/player/fleet/group", "POST", { enable: true });
    if (r && r.status) renderStatus(r.status);
  });

  document.getElementById("panel-linein-btn")?.addEventListener("click", async () => {
    const r = await api("/api/player/linein/start", "POST", {});
    if (r && r.status) renderStatus(r.status);
  });

  // --- Veggpanel Hus-Intercom (Hurtigmeldinger + Mikrofonopptak) ---
  const icModal = document.getElementById("panel-intercom-modal");
  let panelRec = null;
  let panelStream = null;
  let panelChunks = [];
  let panelRecTimer = null;

  function stopPanelMic() {
    if (panelRecTimer) {
      clearTimeout(panelRecTimer);
      panelRecTimer = null;
    }
    if (panelRec && panelRec.state !== "inactive") {
      try { panelRec.stop(); } catch (_e) {}
    }
    panelRec = null;
    if (panelStream) {
      panelStream.getTracks().forEach((t) => t.stop());
      panelStream = null;
    }
    const rBtn = document.getElementById("panel-ic-record-btn");
    if (rBtn) {
      rBtn.textContent = (window.MidioI18n && window.MidioI18n.t) ? window.MidioI18n.t("panel_intercom_hold") : "🎙 Trykk for å ta opp tale";
      rBtn.className = "w-full rounded-2xl bg-amber-500 px-4 py-3.5 text-sm font-black text-zinc-950 shadow-lg active:scale-[0.98]";
    }
  }

  function closePanelIntercom() {
    stopPanelMic();
    icModal?.classList.add("hidden");
    icModal?.classList.remove("flex");
  }

  async function sendPanelIntercom({ message = "", preset = "chime", audio_b64 = "" }) {
    const alsoPeers = Boolean(document.getElementById("panel-ic-peers-cb")?.checked);
    const r = await api("/api/player/intercom", "POST", {
      message,
      preset,
      audio_b64,
      also_peers: alsoPeers,
      announce_volume: 74,
    });
    if (r && r.ok) {
      showPanelToast("Sendt til høyttalere og skjermer!");
      closePanelIntercom();
      pollStatusAndViz();
    } else {
      showPanelToast((r && r.error) || "Kunne ikke sende melding");
    }
  }

  document.getElementById("panel-intercom-banner-close")?.addEventListener("click", () => {
    const box = document.getElementById("panel-intercom-banner");
    if (box?.dataset.bannerId) dismissedPanelBannerId = box.dataset.bannerId;
    box?.classList.add("hidden");
    box?.classList.remove("flex");
  });
  document.getElementById("panel-intercom-open-btn")?.addEventListener("click", () => {
    icModal?.classList.remove("hidden");
    icModal?.classList.add("flex");
  });
  document.getElementById("panel-intercom-close-btn")?.addEventListener("click", closePanelIntercom);
  icModal?.addEventListener("click", (ev) => {
    if (ev.target === icModal) closePanelIntercom();
  });
  document.querySelectorAll(".panel-ic-quick-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      sendPanelIntercom({
        preset: btn.getAttribute("data-panel-ic-preset") || "chime",
        message: btn.getAttribute("data-panel-ic-msg") || "",
      });
    });
  });
  document.getElementById("panel-ic-record-btn")?.addEventListener("click", async () => {
    const rBtn = document.getElementById("panel-ic-record-btn");
    const stEl = document.getElementById("panel-ic-status");
    if (panelRec && panelRec.state === "recording") {
      panelRec.stop();
      return;
    }
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || typeof MediaRecorder === "undefined") {
      showPanelToast("Krever HTTPS for mikrofontilgang");
      return;
    }
    try {
      panelStream = await navigator.mediaDevices.getUserMedia({ audio: true });
      panelChunks = [];
      const mime = MediaRecorder.isTypeSupported("audio/webm;codecs=opus")
        ? "audio/webm;codecs=opus"
        : (MediaRecorder.isTypeSupported("audio/mp4") ? "audio/mp4" : "");
      panelRec = mime ? new MediaRecorder(panelStream, { mimeType: mime }) : new MediaRecorder(panelStream);
      panelRec.ondataavailable = (e) => {
        if (e.data && e.data.size > 0) panelChunks.push(e.data);
      };
      panelRec.onstop = () => {
        const blob = new Blob(panelChunks, { type: mime || "audio/webm" });
        stopPanelMic();
        if (stEl) stEl.textContent = "Sender talemelding...";
        const reader = new FileReader();
        reader.onloadend = async () => {
          const s = String(reader.result || "");
          const b64 = s.includes(",") ? s.split(",", 2)[1] : "";
          if (b64) {
            await sendPanelIntercom({ message: "🎙️ Talemelding fra veggpanel", preset: "chime", audio_b64: b64 });
          }
          if (stEl) stEl.textContent = "Senker musikken mykt (-18 dB) og spiller gong + melding";
        };
        reader.readAsDataURL(blob);
      };
      panelRec.start();
      if (rBtn) {
        rBtn.textContent = (window.MidioI18n && window.MidioI18n.t) ? window.MidioI18n.t("panel_intercom_send") : "⏹ Send talemelding nå";
        rBtn.className = "w-full animate-pulse rounded-2xl bg-rose-500 px-4 py-3.5 text-sm font-black text-white shadow-lg";
      }
      if (stEl) stEl.textContent = "🔴 Tar opp tale nå (maks 15 sek)...";
      panelRecTimer = setTimeout(() => {
        if (panelRec && panelRec.state === "recording") panelRec.stop();
      }, 15000);
    } catch (_err) {
      stopPanelMic();
      showPanelToast("Fikk ikke tilgang til mikrofonen");
    }
  });

  syncPanelThemeUi(document.documentElement.dataset.theme || "spatial");
  dismissBootSplash();
  updateClockAndNightDim();
  refreshNrkGuide();
  refreshPanelAudiobookShortcut();
  pollStatusAndViz();
  setInterval(updateClockAndNightDim, 10000);
  setInterval(pollStatusAndViz, 1500);
  setInterval(pollVizFast, 320);
  setInterval(refreshNrkGuide, 35000);
  setInterval(refreshPanelAudiobookShortcut, 25000);
})();

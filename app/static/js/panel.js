/* Midio Dedikert Veggpanel & Kiosk (/panel) – Taktil berøringsstyring, Nattdemping, NRK Live & Analoge VU-metere */
(function () {
  "use strict";

  const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute("content") || "";
  const rootEl = document.getElementById("wall-panel-root");
  let showAnalogVu = false;
  let manualNightDim = false;
  let lastTouchTs = Date.now();
  let curStatus = null;
  let vuAnimL = -42;
  let vuAnimR = -42;
  let vuTargetL = -42;
  let vuTargetR = -42;
  let peakL = -42;
  let peakR = -42;

  function dismissBootSplash() {
    const sp = document.getElementById("midio-boot-splash");
    if (sp) sp.classList.add("midio-boot-splash--hide");
  }

  async function api(path, method, body) {
    const opts = {
      method: method || "GET",
      headers: { "X-CSRF-Token": csrfToken },
    };
    if (body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const resp = await fetch(path, opts);
    return resp.json();
  }

  function updateClockAndNightDim() {
    const now = new Date();
    const hh = String(now.getHours()).padStart(2, "0");
    const mm = String(now.getMinutes()).padStart(2, "0");
    const clockEl = document.getElementById("panel-clock");
    if (clockEl) clockEl.textContent = `${hh}:${mm}`;

    const mins = now.getHours() * 60 + now.getMinutes();
    const isNightHour = mins >= (22 * 60 + 30) || mins < (6 * 60 + 30);
    const idleMs = Date.now() - lastTouchTs;
    const shouldDim = manualNightDim || (isNightHour && idleMs > 60000) || idleMs > 240000;
    if (rootEl) {
      rootEl.classList.toggle("panel-night-dim", shouldDim);
      rootEl.classList.toggle("panel-awake", !shouldDim);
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

    // Peak LED
    ctx.beginPath();
    ctx.arc(x + w - 22, y + 20, 6, 0, Math.PI * 2);
    ctx.fillStyle = pkDb >= -0.4 ? "#ef4444" : "#451a1a";
    ctx.fill();

    // Needle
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

  function animateVuLoop() {
    if (showAnalogVu) {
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
    }
    requestAnimationFrame(animateVuLoop);
  }

  function renderStatus(st) {
    if (!st) return;
    curStatus = st;
    const playing = Boolean(st.playing);
    const src = (st.source || "idle").toUpperCase();
    const tr = st.track || {};
    const station = st.station || {};

    const srcBadge = document.getElementById("panel-source-badge");
    if (srcBadge) srcBadge.textContent = playing ? src : "KLAR";

    const titleEl = document.getElementById("panel-track-title");
    const artistEl = document.getElementById("panel-track-artist");
    if (titleEl) titleEl.textContent = playing ? (tr.title || station.name || "Spiller nå") : "Klar til avspilling";
    if (artistEl) artistEl.textContent = playing ? (tr.artist || station.subtitle || station.name || "") : "Trykk på en kanal til høyre";

    const artImg = document.getElementById("panel-artwork-img");
    if (artImg) {
      const artFileUrl = tr.artwork_file
        ? (String(tr.artwork_file).startsWith("/") && !String(tr.artwork_file).startsWith("/run/")
            ? tr.artwork_file
            : `/artwork/current?v=${encodeURIComponent(String(tr.artwork_file))}`)
        : "";
      const nextSrc = tr.live_artwork_url || artFileUrl || (station.logo_filename ? `/logos/${encodeURIComponent(station.logo_filename)}` : "/static/icons/icon-512.png");
      if (artImg.getAttribute("src") !== nextSrc) artImg.setAttribute("src", nextSrc);
    }

    const playBtn = document.getElementById("panel-play-stop-btn");
    if (playBtn) {
      playBtn.textContent = playing ? "■ Stopp" : "▶ Spill";
    }

    const muteBtn = document.getElementById("panel-mute-btn");
    if (muteBtn) muteBtn.textContent = st.muted ? "🔇" : "🔊";

    const volSlider = document.getElementById("panel-vol-slider");
    const volVal = document.getElementById("panel-vol-value");
    if (volSlider && document.activeElement !== volSlider) {
      volSlider.value = String(st.volume ?? 55);
    }
    if (volVal) volVal.textContent = st.muted ? "DEMPET" : `${st.volume ?? 55}%`;

    const nrkBtn = document.getElementById("panel-nrk-restart-btn");
    if (nrkBtn) {
      const isNrkRadio = playing && st.source === "radio" && Boolean(station.nrk_channel_id || station.category === "nrk");
      nrkBtn.classList.toggle("hidden", !isNrkRadio);
    }

    document.querySelectorAll(".panel-station-tile").forEach((tile) => {
      const active = playing && st.source === "radio" && String(station.id) === tile.dataset.stationId;
      tile.classList.toggle("border-amber-400", active);
      tile.classList.toggle("bg-amber-500/15", active);
      tile.classList.toggle("border-white/12", !active);
    });
  }

  async function pollStatusAndViz() {
    try {
      const data = await api("/api/player/status");
      if (data && data.status) renderStatus(data.status);
    } catch (_e) {}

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
        const timeEl = tile.querySelector(".panel-nrk-time");
        const barEl = tile.querySelector(".panel-nrk-bar");
        if (progEl && info.program_title) progEl.textContent = info.program_title;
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

  document.getElementById("panel-night-toggle")?.addEventListener("click", () => {
    manualNightDim = !manualNightDim;
    updateClockAndNightDim();
  });

  document.getElementById("panel-viz-stage")?.addEventListener("click", () => {
    showAnalogVu = !showAnalogVu;
    document.getElementById("panel-artwork-img")?.classList.toggle("hidden", showAnalogVu);
    document.getElementById("panel-vu-canvas")?.classList.toggle("hidden", !showAnalogVu);
  });

  document.getElementById("panel-play-stop-btn")?.addEventListener("click", async () => {
    if (curStatus && curStatus.playing) {
      const r = await api("/api/player/stop", "POST", {});
      if (r.status) renderStatus(r.status);
    } else {
      const firstTile = document.querySelector(".panel-station-tile");
      if (firstTile) {
        const r = await api("/api/player/play", "POST", { station_id: Number(firstTile.dataset.stationId) });
        if (r.status) renderStatus(r.status);
      }
    }
  });

  document.getElementById("panel-mute-btn")?.addEventListener("click", async () => {
    const nextMuted = !(curStatus && curStatus.muted);
    await api("/api/player/volume", "POST", { muted: nextMuted });
    pollStatusAndViz();
  });

  let volTimer = null;
  document.getElementById("panel-vol-slider")?.addEventListener("input", (ev) => {
    const v = Number(ev.target.value);
    const lbl = document.getElementById("panel-vol-value");
    if (lbl) lbl.textContent = `${v}%`;
    if (volTimer) clearTimeout(volTimer);
    volTimer = setTimeout(() => {
      api("/api/player/volume", "POST", { volume: v, muted: false });
    }, 90);
  });

  document.getElementById("panel-nrk-restart-btn")?.addEventListener("click", async () => {
    const st = curStatus && curStatus.station;
    const r = await api("/api/player/nrk/restart", "POST", { station_id: st ? st.id : null });
    if (r && r.status) renderStatus(r.status);
  });

  document.querySelectorAll(".panel-station-tile").forEach((tile) => {
    tile.addEventListener("click", async () => {
      const sid = Number(tile.dataset.stationId);
      const r = await api("/api/player/play", "POST", { station_id: sid });
      if (r && r.status) renderStatus(r.status);
    });
  });

  document.querySelectorAll(".panel-preset-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const pid = Number(btn.dataset.presetId);
      const r = await api("/api/player/presets/apply", "POST", { preset_id: pid });
      if (r && r.status) renderStatus(r.status);
    });
  });

  document.getElementById("panel-fleet-group-btn")?.addEventListener("click", async () => {
    const r = await api("/api/player/fleet/group", "POST", { enable: true });
    if (r && r.status) renderStatus(r.status);
  });

  document.getElementById("panel-linein-btn")?.addEventListener("click", async () => {
    const r = await api("/api/player/linein/start", "POST", {});
    if (r && r.status) renderStatus(r.status);
  });

  dismissBootSplash();
  updateClockAndNightDim();
  refreshNrkGuide();
  pollStatusAndViz();
  requestAnimationFrame(animateVuLoop);
  setInterval(updateClockAndNightDim, 10000);
  setInterval(pollStatusAndViz, 450);
  setInterval(refreshNrkGuide, 35000);
})();

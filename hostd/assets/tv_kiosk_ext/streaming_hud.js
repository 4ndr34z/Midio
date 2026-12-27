/* Midio Streaming TV HUD & 10-Fots Romlig D-Pad Navigasjon (lukket Shadow DOM)
 * - Lar deg navigere NRK TV, Netflix, Prime Video og Disney+ kort-til-kort med piltaster + OK akkurat som i et TV-grensesnitt
 * - Gul tast veksler mellom «TV-Fokus» (standard) og «Peker»
 * - 100 % isolert fra nettsidens egen CSS/React med ren DOM-bygging (createElement / textContent)
 */
(function () {
  "use strict";

  if (window.top !== window.self) return;
  if (document.getElementById("__midio_tv_stream_host__")) return;

  const SERVICES = [
    { id: "nrk_tv", label: "NRK TV", url: "https://tv.nrk.no/" },
    { id: "netflix", label: "Netflix", url: "https://www.netflix.com/" },
    { id: "prime_video", label: "Prime Video", url: "https://www.primevideo.com/" },
    { id: "disney_plus", label: "Disney+", url: "https://www.disneyplus.com/" },
    { id: "apple_tv", label: "Apple TV+", url: "https://tv.apple.com/no" },
    { id: "home", label: "↩ Tilbake til Midio", url: "http://127.0.0.1/?tv_kiosk=1#tv_home=1" },
  ];

  const CANDIDATE_SELECTOR = [
    "a[href]",
    "button",
    "input",
    "select",
    "textarea",
    "summary",
    "[role='button']",
    "[role='link']",
    "[role='tab']",
    "[role='menuitem']",
    "[role='option']",
    "[role='radio']",
    "[role='checkbox']",
    "[role='switch']",
    "[role='slider']",
    "[tabindex]:not([tabindex='-1'])",
    "[data-uia]",
    "[data-testid]",
    "[data-automation-id]",
  ].join(",");

  const PRIMARY_TAGS = new Set(["a", "button", "input", "select", "textarea", "summary"]);
  const INTERACTIVE_ROLES = new Set([
    "button",
    "link",
    "tab",
    "menuitem",
    "option",
    "radio",
    "checkbox",
    "switch",
    "slider",
  ]);

  const host = document.createElement("div");
  host.id = "__midio_tv_stream_host__";
  host.style.cssText = "position:fixed;inset:0;pointer-events:none;z-index:2147483646;";
  const shadow = host.attachShadow({ mode: "closed" });

  const style = document.createElement("style");
  style.textContent = `
    * { box-sizing: border-box; font-family: system-ui, -apple-system, sans-serif; }
    .focus-frame {
      position: fixed;
      left: 0;
      top: 0;
      width: 0;
      height: 0;
      border-radius: 14px;
      border: 3.5px solid #ffffff;
      box-shadow: 0 0 0 4px #f59e0b, 0 12px 34px rgba(0, 0, 0, 0.88);
      background: rgba(245, 158, 11, 0.08);
      pointer-events: none;
      transition: left 75ms ease-out, top 75ms ease-out, width 75ms ease-out, height 75ms ease-out, opacity 180ms ease;
      z-index: 9;
    }
    .focus-frame.is-hidden { opacity: 0; }
    .focus-frame.is-clicking {
      box-shadow: 0 0 0 5px #38bdf8, 0 8px 24px rgba(0, 0, 0, 0.9);
      background: rgba(56, 189, 248, 0.18);
    }

    .cursor-ring {
      position: fixed;
      width: 26px;
      height: 26px;
      margin-left: -13px;
      margin-top: -13px;
      border-radius: 9999px;
      border: 3px solid #ffffff;
      box-shadow: 0 0 0 4px #38bdf8, 0 4px 14px rgba(0,0,0,0.85);
      background: rgba(56, 189, 248, 0.28);
      pointer-events: none;
      transition: opacity 0.2s ease;
      z-index: 10;
    }
    .cursor-ring::after {
      content: "";
      position: absolute;
      left: 50%;
      top: 50%;
      width: 5px;
      height: 5px;
      margin-left: -2.5px;
      margin-top: -2.5px;
      border-radius: 9999px;
      background: #ffffff;
    }
    .cursor-ring.is-hidden { opacity: 0; }
    .cursor-ring.is-clicking { transform: scale(0.82); background: rgba(245, 158, 11, 0.65); }

    .hud-pill {
      position: fixed;
      top: 12px;
      left: 50%;
      transform: translateX(-50%);
      display: flex;
      align-items: center;
      gap: 11px;
      padding: 6px 14px;
      border-radius: 9999px;
      background: rgba(11, 13, 19, 0.90);
      border: 1px solid rgba(255, 255, 255, 0.16);
      color: #f4f4f5;
      font-size: 11.5px;
      font-weight: 700;
      box-shadow: 0 10px 28px rgba(0,0,0,0.72);
      pointer-events: auto;
      transition: opacity 0.25s ease;
      z-index: 11;
    }
    .hud-pill.is-faded { opacity: 0; pointer-events: none; }
    .dot { display: inline-block; width: 8px; height: 8px; border-radius: 9999px; margin-right: 5px; }
    .dot-red { background: #f43f5e; }
    .dot-green { background: #10b981; }
    .dot-yellow { background: #fbbf24; }
    .dot-blue { background: #38bdf8; }
    .home-btn {
      cursor: pointer;
      border: none;
      background: rgba(244, 63, 94, 0.18);
      color: #ffe4e6;
      border-radius: 9999px;
      padding: 3px 10px;
      font-size: 11.5px;
      font-weight: 800;
    }

    .modal-wrap {
      position: fixed;
      inset-inline: 0;
      bottom: 0;
      display: flex;
      justify-content: center;
      padding: 18px;
      background: linear-gradient(180deg, rgba(0,0,0,0) 0%, rgba(0,0,0,0.84) 28%);
      pointer-events: auto;
      z-index: 12;
    }
    .modal-wrap.hidden { display: none; }
    .panel {
      width: 100%;
      max-width: 980px;
      background: rgba(14, 15, 20, 0.97);
      border: 1.5px solid rgba(255, 255, 255, 0.15);
      border-radius: 24px;
      padding: 16px 18px;
      color: #ffffff;
      box-shadow: 0 24px 56px rgba(0,0,0,0.92);
    }
    .kbd-split {
      display: grid;
      grid-template-columns: 224px minmax(0, 1fr);
      gap: 14px;
      align-items: stretch;
    }
    .qr-card {
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      text-align: center;
      border-radius: 18px;
      border: 1.5px solid rgba(52, 211, 153, 0.45);
      background: rgba(16, 185, 129, 0.1);
      padding: 10px;
      gap: 6px;
    }
    .qr-code-badge {
      font-size: 16px;
      font-weight: 900;
      letter-spacing: 0.12em;
      color: #6ee7b7;
      background: rgba(0, 0, 0, 0.55);
      border: 1px solid rgba(110, 231, 183, 0.4);
      border-radius: 10px;
      padding: 3px 10px;
    }
    .qr-sub {
      font-size: 11px;
      line-height: 1.3;
      color: #d1fae5;
      font-weight: 600;
    }
    .auth-hint-pill {
      position: fixed;
      bottom: 18px;
      right: 18px;
      display: flex;
      align-items: center;
      gap: 8px;
      padding: 9px 15px;
      border-radius: 9999px;
      background: rgba(6, 78, 59, 0.94);
      border: 1.5px solid rgba(52, 211, 153, 0.7);
      color: #ecfdf5;
      font-size: 12px;
      font-weight: 800;
      box-shadow: 0 10px 28px rgba(0,0,0,0.82);
      pointer-events: auto;
      cursor: pointer;
      z-index: 11;
    }
    .auth-hint-pill.hidden { display: none; }
    .panel-head {
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 10px;
      font-size: 13px;
      font-weight: 800;
      color: #fcd34d;
    }
    .kbd-row {
      display: grid;
      grid-template-columns: repeat(11, minmax(0, 1fr));
      gap: 6px;
      margin-top: 6px;
    }
    .kbd-bottom {
      display: grid;
      grid-template-columns: repeat(7, minmax(0, 1fr));
      gap: 6px;
      margin-top: 8px;
    }
    .svc-row {
      display: grid;
      grid-template-columns: repeat(6, minmax(0, 1fr));
      gap: 8px;
      margin-top: 8px;
    }
    .dsp-row {
      display: grid;
      grid-template-columns: repeat(6, minmax(0, 1fr));
      gap: 7px;
      margin-top: 6px;
    }
    .fx-row {
      display: grid;
      grid-template-columns: repeat(5, minmax(0, 1fr));
      gap: 7px;
      margin-top: 6px;
    }
    .spk-row {
      display: grid;
      grid-template-columns: repeat(4, minmax(0, 1fr));
      gap: 7px;
      margin-top: 6px;
    }
    .sec-lbl {
      margin-top: 10px;
      font-size: 11px;
      font-weight: 800;
      letter-spacing: 0.06em;
      text-transform: uppercase;
      color: #94a3b8;
    }
    .kbtn {
      border: 1.5px solid rgba(255,255,255,0.16);
      background: rgba(255,255,255,0.08);
      color: #ffffff;
      border-radius: 12px;
      padding: 10px 6px;
      font-size: 13px;
      font-weight: 800;
      text-align: center;
      cursor: pointer;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }
    .kbtn.is-active {
      border-color: rgba(52, 211, 153, 0.75);
      background: rgba(16, 185, 129, 0.24);
      color: #d1fae5;
    }
    .kbtn.is-active-fx {
      border-color: rgba(251, 146, 60, 0.85);
      background: rgba(249, 115, 22, 0.26);
      color: #ffedd5;
    }
    .kbtn.is-focused {
      outline: 3px solid #ffffff;
      box-shadow: 0 0 0 4px #38bdf8;
      background: #0284c7;
      color: #ffffff;
    }
    .kbtn.primary {
      background: #f59e0b;
      color: #09090b;
      border-color: #fbbf24;
    }
    .pill-btn {
      cursor: pointer;
      border: none;
      background: transparent;
      color: #f4f4f5;
      padding: 2px 4px;
      font-size: 12px;
      font-weight: 700;
    }
  `;
  shadow.appendChild(style);

  const focusFrameEl = document.createElement("div");
  focusFrameEl.className = "focus-frame is-hidden";
  shadow.appendChild(focusFrameEl);

  const cursorEl = document.createElement("div");
  cursorEl.className = "cursor-ring is-hidden";
  cursorEl.style.left = "960px";
  cursorEl.style.top = "520px";
  shadow.appendChild(cursorEl);

  const hudPill = document.createElement("div");
  hudPill.className = "hud-pill";
  const makeHudItem = (dotCls, txt) => {
    const sp = document.createElement("span");
    const d = document.createElement("span");
    d.className = "dot " + dotCls;
    sp.appendChild(d);
    sp.appendChild(document.createTextNode(txt));
    return sp;
  };
  const homeBtn = document.createElement("button");
  homeBtn.type = "button";
  homeBtn.className = "home-btn";
  homeBtn.appendChild(makeHudItem("dot-red", "Midio"));
  homeBtn.addEventListener("click", () => {
    chrome.runtime.sendMessage({ type: "hud_go_home" });
  });
  const kbdBtn = document.createElement("button");
  kbdBtn.type = "button";
  kbdBtn.className = "pill-btn";
  kbdBtn.appendChild(makeHudItem("dot-green", "Innlogging & Tastatur"));
  kbdBtn.addEventListener("click", () => {
    if (overlayState === "kbd") closeOverlay();
    else openKeyboard();
  });

  const audioBtn = document.createElement("button");
  audioBtn.type = "button";
  audioBtn.className = "pill-btn";
  const modeSpan = makeHudItem("dot-yellow", "Lyd & Lys");
  audioBtn.appendChild(modeSpan);
  audioBtn.addEventListener("click", () => {
    if (overlayState === "audio") closeOverlay();
    else openAudioMoodOverlay();
  });

  const svcBtn = document.createElement("button");
  svcBtn.type = "button";
  svcBtn.className = "pill-btn";
  svcBtn.appendChild(makeHudItem("dot-blue", "Tjenester"));
  svcBtn.addEventListener("click", () => {
    if (overlayState === "switcher") closeOverlay();
    else openSwitcher();
  });

  hudPill.appendChild(homeBtn);
  hudPill.appendChild(kbdBtn);
  hudPill.appendChild(audioBtn);
  hudPill.appendChild(svcBtn);
  shadow.appendChild(hudPill);

  const modalWrap = document.createElement("div");
  modalWrap.className = "modal-wrap hidden";
  const panelEl = document.createElement("div");
  panelEl.className = "panel";
  modalWrap.appendChild(panelEl);
  shadow.appendChild(modalWrap);

  const authHintPill = document.createElement("button");
  authHintPill.type = "button";
  authHintPill.className = "auth-hint-pill hidden";
  const authHintTextItem = makeHudItem("dot-green", "📱 Enhetsinnlogging: Trykk GRØNN tast for å logge inn med mobil (QR)");
  authHintPill.appendChild(authHintTextItem);
  authHintPill.addEventListener("click", () => openKeyboard());
  shadow.appendChild(authHintPill);

  (document.documentElement || document.body).appendChild(host);

  let hudTimer = null;
  let cursorTimer = null;
  let focusFadeTimer = null;
  let authNoticeTimer = null;
  let overlayState = "none"; // "none" | "kbd" | "switcher" | "audio"
  let currentMode = "spatial"; // "spatial" | "pointer"
  let kbdUpper = false;
  let kbdSymbols = false;
  let activeAuthStage = "";
  let webauthnModalActive = false;
  let transientAuthNotice = "";
  let kbdRows = [];
  let focusR = 0;
  let focusC = 0;

  // Romlig D-Pad fokustilstand
  let focusedEl = null;
  let focusVisible = false;
  let lastUrlHref = window.location.href;

  function setAuthHintLabel(txt) {
    const spans = authHintTextItem.querySelectorAll("span");
    const lblSpan = spans.length > 1 ? spans[spans.length - 1] : authHintTextItem;
    lblSpan.textContent = txt;
  }

  function syncAuthHintVisibility() {
    if (webauthnModalActive) {
      setAuthHintLabel("🔑 Skann Passkey-QR midt på TV-en med mobilkameraet • Tilbake avbryter");
      authHintPill.classList.remove("hidden");
      return;
    }
    if (transientAuthNotice) {
      setAuthHintLabel(transientAuthNotice);
      authHintPill.classList.remove("hidden");
      return;
    }
    setAuthHintLabel("📱 Enhetsinnlogging: Trykk GRØNN tast for å logge inn med mobil (QR)");
    const showHint = Boolean(activeAuthStage) && overlayState === "none" && !isActiveFullscreenOrLargeVideo();
    authHintPill.classList.toggle("hidden", !showHint);
  }

  function isActiveFullscreenOrLargeVideo() {
    if (document.fullscreenElement) return true;
    const hostName = (window.location.hostname || "").toLowerCase();
    const pathName = window.location.pathname || "/";
    if (hostName.endsWith("netflix.com")) {
      return pathName.startsWith("/watch");
    }
    if (hostName.endsWith("disneyplus.com")) {
      return pathName.includes("/video/") || pathName.includes("/play/");
    }
    const vw = window.innerWidth || 1920;
    const vh = window.innerHeight || 1080;
    const vids = document.querySelectorAll("video");
    for (let i = 0; i < vids.length; i += 1) {
      const v = vids[i];
      if (v.paused || v.ended || v.muted || v.readyState < 2) continue;
      const r = v.getBoundingClientRect();
      // Støtt også 2.39:1 letterbox-kinofilmer på Prime Video og Apple TV+ (r.height ~ 0.54 * vh ved full bredde)
      if (r.width >= vw * 0.82 && r.height >= vh * 0.50) {
        return true;
      }
    }
    return false;
  }

  function scheduleFocusAutoHideIfVideo() {
    if (focusFadeTimer) clearTimeout(focusFadeTimer);
    focusFadeTimer = setTimeout(() => {
      if (isActiveFullscreenOrLargeVideo() && overlayState === "none") {
        focusFrameEl.classList.add("is-hidden");
        focusVisible = false;
      }
    }, 3800);
  }

    function updateFocusFramePosition() {
    if (!focusedEl || currentMode !== "spatial" || !document.contains(focusedEl)) {
      focusFrameEl.classList.add("is-hidden");
      focusVisible = false;
      return null;
    }
    const visFocused =
      (focusedEl.classList && focusedEl.classList.contains("a-button-input") && focusedEl.closest && focusedEl.closest(".a-button")) ||
      focusedEl;
    const r = visFocused.getBoundingClientRect();
    const vw = window.innerWidth || 1920;
    const vh = window.innerHeight || 1080;
    if (r.width < 12 || r.height < 12 || r.bottom < 0 || r.top > vh || r.right < 0 || r.left > vw) {
      focusFrameEl.classList.add("is-hidden");
      focusVisible = false;
      return null;
    }
    const pad = 4;
    const left = Math.max(2, Math.round(r.left - pad));
    const top = Math.max(2, Math.round(r.top - pad));
    const width = Math.min(vw - left - 2, Math.round(r.width + pad * 2));
    const height = Math.min(vh - top - 2, Math.round(r.height + pad * 2));
    focusFrameEl.style.left = left + "px";
    focusFrameEl.style.top = top + "px";
    focusFrameEl.style.width = width + "px";
    focusFrameEl.style.height = height + "px";
    const br = Math.min(22, Math.max(10, Math.round(Math.min(width, height) * 0.14)));
    focusFrameEl.style.borderRadius = br + "px";
    focusFrameEl.classList.remove("is-hidden");
    focusVisible = true;
    return {
      cx: Math.round(r.left + r.width * 0.5),
      cy: Math.round(r.top + r.height * 0.5),
      rect: r,
    };
  }

  window.addEventListener(
    "scroll",
    () => {
      if (focusVisible && focusedEl) updateFocusFramePosition();
    },
    { passive: true, capture: true }
  );
  window.addEventListener(
    "resize",
    () => {
      if (focusVisible && focusedEl) updateFocusFramePosition();
    },
    { passive: true }
  );

  function wakeHud(showCursor) {
    hudPill.classList.remove("is-faded");
    if (hudTimer) clearTimeout(hudTimer);
    hudTimer = setTimeout(() => {
      if (overlayState === "none") hudPill.classList.add("is-faded");
    }, 2800);

    if (showCursor) {
      cursorEl.classList.remove("is-hidden");
      if (cursorTimer) clearTimeout(cursorTimer);
      cursorTimer = setTimeout(() => {
        cursorEl.classList.add("is-hidden");
      }, 3200);
    } else {
      cursorEl.classList.add("is-hidden");
    }
  }

  function isPrimaryInteractive(el) {
    const tag = el.tagName ? el.tagName.toLowerCase() : "";
    if (PRIMARY_TAGS.has(tag)) return true;
    const role = (el.getAttribute("role") || "").toLowerCase();
    if (INTERACTIVE_ROLES.has(role)) return true;
    return false;
  }

  function isElementCandidateUsable(el, vw, vh) {
    if (!el || el === host || host.contains(el)) return false;
    if (el.disabled || el.getAttribute("aria-disabled") === "true") {
      return false;
    }
    const isAmazonBtnInput = Boolean(el.classList && el.classList.contains("a-button-input"));
    if (!isAmazonBtnInput && el.getAttribute("aria-hidden") === "true") {
      return false;
    }
    const tag = el.tagName ? el.tagName.toLowerCase() : "";
    if (tag === "input" && (el.type || "").toLowerCase() === "hidden") return false;

    const visEl = (isAmazonBtnInput && el.closest && el.closest(".a-button")) || el;
    const r = visEl.getBoundingClientRect();
    if (r.width < 20 || r.height < 18) return false;
    // Ignorer store bakgrunns-containere som dekker hele skjermen
    if (r.width > vw * 0.92 && r.height > vh * 0.72) return false;
    if (r.bottom < -40 || r.top > vh + 340 || r.right < -60 || r.left > vw + 280) return false;

    const st = window.getComputedStyle(visEl);
    if (!st || st.display === "none" || st.visibility === "hidden" || parseFloat(st.opacity || "1") <= 0.06) {
      return false;
    }
    if (st.pointerEvents === "none") return false;

    if (!isPrimaryInteractive(el) && !el.hasAttribute("tabindex")) {
      // For data-uia / data-testid / data-automation-id: krev cursor: pointer så vi kun tar ekte klikkbare kort
      if (st.cursor !== "pointer") return false;
    }
    return true;
  }

  function findActiveModalScope() {
    const vw = window.innerWidth || 1920;
    const vh = window.innerHeight || 1080;
    const modals = document.querySelectorAll(
      "[aria-modal='true'], [role='dialog'], .previewModal--container, .previewModal--wrapper, [data-uia='preview-modal-container']"
    );
    let best = null;
    let bestArea = 0;
    for (let i = 0; i < modals.length; i += 1) {
      const m = modals[i];
      if (host.contains(m)) continue;
      const st = window.getComputedStyle(m);
      if (!st || st.display === "none" || st.visibility === "hidden" || parseFloat(st.opacity || "1") <= 0.1) {
        continue;
      }
      const r = m.getBoundingClientRect();
      if (r.width >= 240 && r.height >= 160 && r.bottom > 40 && r.top < vh - 40 && r.right > 40 && r.left < vw - 40) {
        const area = r.width * r.height;
        if (area >= bestArea) {
          bestArea = area;
          best = m;
        }
      }
    }
    return best;
  }

  function collectSpatialCandidates() {
    const vw = window.innerWidth || 1920;
    const vh = window.innerHeight || 1080;
    const modalScope = findActiveModalScope();
    let rawNodes = modalScope ? modalScope.querySelectorAll(CANDIDATE_SELECTOR) : null;
    if (!rawNodes || rawNodes.length === 0) {
      rawNodes = document.querySelectorAll(CANDIDATE_SELECTOR);
    }
    const prelim = [];
    for (let i = 0; i < rawNodes.length; i += 1) {
      const el = rawNodes[i];
      if (!isElementCandidateUsable(el, vw, vh)) continue;
      const r = el.getBoundingClientRect();
      prelim.push({
        el,
        rect: r,
        area: r.width * r.height,
        cx: r.left + r.width * 0.5,
        cy: r.top + r.height * 0.5,
        primary: isPrimaryInteractive(el),
      });
    }

    // Prioriter primære interaktive elementer (a/button/input/role=button) foran ytre/indre div-wrappere
    prelim.sort((a, b) => {
      if (a.primary !== b.primary) return a.primary ? -1 : 1;
      return a.area - b.area;
    });

    const accepted = [];
    for (let i = 0; i < prelim.length; i += 1) {
      const cand = prelim[i];
      let duplicate = false;
      for (let j = 0; j < accepted.length; j += 1) {
        const ex = accepted[j];
        if (Math.abs(cand.cx - ex.cx) < 14 && Math.abs(cand.cy - ex.cy) < 14) {
          duplicate = true;
          break;
        }
        if (ex.el.contains(cand.el) || cand.el.contains(ex.el)) {
          const minA = Math.min(cand.area, ex.area);
          const maxA = Math.max(cand.area, ex.area);
          if (minA / Math.max(1, maxA) >= 0.42 || ex.primary) {
            duplicate = true;
            break;
          }
        }
      }
      if (!duplicate) {
        accepted.push(cand);
      }
    }
    return accepted;
  }

  function findScrollableAncestor(el, axis) {
    let cur = el ? el.parentElement : null;
    while (cur && cur !== document.body && cur !== document.documentElement) {
      const st = window.getComputedStyle(cur);
      if (axis === "y") {
        const ovy = st.overflowY;
        if ((ovy === "auto" || ovy === "scroll") && cur.scrollHeight > cur.clientHeight + 24) {
          return cur;
        }
      } else {
        const ovx = st.overflowX;
        if ((ovx === "auto" || ovx === "scroll") && cur.scrollWidth > cur.clientWidth + 24) {
          return cur;
        }
      }
      cur = cur.parentElement;
    }
    return null;
  }

  function ensureElementComfortablyInView(el) {
    if (!el) return;
    const vw = window.innerWidth || 1920;
    const vh = window.innerHeight || 1080;
    const r = el.getBoundingClientRect();
    const topMargin = 88;
    const botMargin = 104;

    let dy = 0;
    if (r.top < topMargin) {
      dy = r.top - topMargin - 36;
    } else if (r.bottom > vh - botMargin) {
      dy = r.bottom - (vh - botMargin) + 44;
    }
    if (Math.abs(dy) > 4) {
      const scY = findScrollableAncestor(el, "y");
      if (scY) {
        scY.scrollTop += dy;
      } else {
        window.scrollBy(0, dy);
      }
    }

    const r2 = el.getBoundingClientRect();
    let dx = 0;
    if (r2.left < 48) {
      dx = r2.left - 72;
    } else if (r2.right > vw - 48) {
      dx = r2.right - (vw - 72);
    }
    if (Math.abs(dx) > 4) {
      const scX = findScrollableAncestor(el, "x");
      if (scX) {
        scX.scrollLeft += dx;
      }
    }
  }

  function applySpatialFocus(el) {
    if (!el) return null;
    focusedEl = el;
    ensureElementComfortablyInView(el);
    const tag = el.tagName ? el.tagName.toLowerCase() : "";
    if (tag === "input" || tag === "textarea" || tag === "select") {
      try {
        el.focus({ preventScroll: true });
      } catch (_e) {}
    } else if (document.activeElement && document.activeElement !== document.body) {
      const actTag = document.activeElement.tagName ? document.activeElement.tagName.toLowerCase() : "";
      if (actTag !== "input" && actTag !== "textarea" && actTag !== "select") {
        try {
          document.activeElement.blur();
        } catch (_e) {}
      }
    }
    const pos = updateFocusFramePosition();
    scheduleFocusAutoHideIfVideo();
    if (!pos) return null;
    const vw = window.innerWidth || 1920;
    const vh = window.innerHeight || 1080;
    return {
      x: Math.max(12, Math.min(vw - 12, pos.cx)),
      y: Math.max(12, Math.min(vh - 12, pos.cy)),
    };
  }

  function pickInitialCandidate(candidates, preferPlayerControls) {
    if (!candidates || candidates.length === 0) return null;
    const vw = window.innerWidth || 1920;
    const vh = window.innerHeight || 1080;
    const inView = candidates.filter(
      (c) => c.rect.top >= 0 && c.rect.bottom <= vh + 40 && c.rect.left >= 0 && c.rect.right <= vw + 40
    );
    const pool = inView.length > 0 ? inView : candidates;

    if (preferPlayerControls) {
      // Prioriter «Hopp over intro» / «Neste episode» eller avspillingskontroller i nedre del av skjermen
      let bestCtrl = null;
      let bestScore = Infinity;
      for (let i = 0; i < pool.length; i += 1) {
        const c = pool[i];
        const txt = ((c.el.textContent || "") + " " + (c.el.getAttribute("aria-label") || "")).toLowerCase();
        const isSkipOrNext =
          txt.includes("hopp over") ||
          txt.includes("skip") ||
          txt.includes("neste") ||
          txt.includes("next");
        const score = isSkipOrNext ? -5000 + c.cx : Math.abs(c.cy - vh * 0.86) * 2 + c.cx * 0.3;
        if (score < bestScore) {
          bestScore = score;
          bestCtrl = c;
        }
      }
      if (bestCtrl) return bestCtrl.el;
    }

    // Når en filmdetalj-modal er åpen (f.eks. Netflix /title/... eller ?jbv=...): fremhev «Spill av / Play / Fortsett» først!
    const activeModal = findActiveModalScope();
    if (activeModal) {
      for (let i = 0; i < pool.length; i += 1) {
        const el = pool[i].el;
        const uia = (el.getAttribute("data-uia") || "").toLowerCase();
        const href = (el.getAttribute("href") || "").toLowerCase();
        const lbl = ((el.textContent || "") + " " + (el.getAttribute("aria-label") || "")).trim().toLowerCase();
        if (
          uia.includes("play-button") ||
          el.classList.contains("playLink") ||
          href.startsWith("/watch/") ||
          lbl === "spill av" ||
          lbl === "play" ||
          lbl.startsWith("spill av ") ||
          lbl.startsWith("fortsett") ||
          lbl.startsWith("resume")
        ) {
          return el;
        }
      }
    }

    // Velg første naturlige hovedkort i innholdsflaten (under toppmenyen hvis det finnes kort der, f.eks. profilkort / filmkort)
    const contentCards = pool.filter((c) => c.rect.top >= 82 && c.rect.height >= 34);
    const targetPool = contentCards.length > 0 ? contentCards : pool;
    targetPool.sort((a, b) => a.rect.top * 2.2 + a.rect.left - (b.rect.top * 2.2 + b.rect.left));
    return targetPool[0].el;
  }

  function resolveDirectStreamingAction(el) {
    if (!el) return null;
    const hostName = (window.location.hostname || "").toLowerCase();
    const anchor = el.tagName && el.tagName.toLowerCase() === "a" ? el : (el.closest("a[href]") || el.querySelector("a[href]"));

    if (hostName.endsWith("netflix.com") && anchor) {
      const rawHref = anchor.getAttribute("href") || "";
      const m = rawHref.match(/\/(?:watch|title)\/(\d+)/);
      if (m && m[1]) {
        const videoId = m[1];
        const inModal = Boolean(findActiveModalScope());
        const isPlayBtn =
          anchor.classList.contains("playLink") ||
          ((anchor.getAttribute("data-uia") || "").toLowerCase().includes("play")) ||
          inModal;
        const isBrowsePoster =
          !inModal &&
          !isPlayBtn &&
          (anchor.classList.contains("slider-refocus") ||
            Boolean(anchor.closest(".title-card-container, .slider-item, .galleryLockups, .rowContainer")));
        if (isBrowsePoster) {
          // På Netflix Desktop blokkerer a.slider-refocus direkteklikk uten forutgående muse-hover (e.preventDefault()).
          // Åpne derfor tittelsiden (?jbv=<id> / /title/<id>) direkte – der «Spill av» og episodevalg får fokus med en gang!
          const curUrl = new URL(window.location.href);
          if (curUrl.pathname.startsWith("/browse") || curUrl.pathname.startsWith("/search") || curUrl.pathname.startsWith("/latest")) {
            curUrl.searchParams.set("jbv", videoId);
            return { directUrl: "https://www.netflix.com/title/" + videoId };
          }
          return { directUrl: "https://www.netflix.com/title/" + videoId };
        }
        if (rawHref.startsWith("/watch/")) {
          return { fallbackUrl: new URL(rawHref, window.location.origin).href };
        }
      }
    }

    if (anchor && anchor.href && /^https?:\/\//i.test(anchor.href) && !anchor.href.endsWith("#")) {
      return { fallbackUrl: anchor.href, anchorEl: anchor };
    }
    return null;
  }

  function findBestDirectionalCandidate(curRect, dir, candidates) {
    const curCx = curRect.left + curRect.width * 0.5;
    const curCy = curRect.top + curRect.height * 0.5;
    let best = null;
    let bestScore = Infinity;

    for (let i = 0; i < candidates.length; i += 1) {
      const c = candidates[i];
      if (c.el === focusedEl) continue;
      const dx = c.cx - curCx;
      const dy = c.cy - curCy;
      if (Math.hypot(dx, dy) < 12) continue;

      const overlapY = Math.max(0, Math.min(curRect.bottom, c.rect.bottom) - Math.max(curRect.top, c.rect.top));
      const overlapX = Math.max(0, Math.min(curRect.right, c.rect.right) - Math.max(curRect.left, c.rect.left));

      let primaryDist = 0;
      let crossDist = 0;
      let score = Infinity;

      if (dir === "right") {
        if (dx <= 8 && c.rect.left <= curRect.left + 8) continue;
        // Ikke hopp til en helt annen rad når du blar sidelengs hvis avstanden i Y er stor
        if (overlapY <= 0 && Math.abs(dy) > Math.max(curRect.height, c.rect.height) * 0.95) continue;
        primaryDist = Math.max(1, c.rect.left >= curRect.right - 4 ? c.rect.left - curRect.right : dx);
        crossDist = overlapY > 6 ? Math.abs(dy) * 0.35 : Math.abs(dy) * 4.5 + 140;
        score = primaryDist + crossDist;
      } else if (dir === "left") {
        if (dx >= -8 && c.rect.right >= curRect.right - 8) continue;
        if (overlapY <= 0 && Math.abs(dy) > Math.max(curRect.height, c.rect.height) * 0.95) continue;
        primaryDist = Math.max(1, c.rect.right <= curRect.left + 4 ? curRect.left - c.rect.right : -dx);
        crossDist = overlapY > 6 ? Math.abs(dy) * 0.35 : Math.abs(dy) * 4.5 + 140;
        score = primaryDist + crossDist;
      } else if (dir === "down") {
        if (dy <= 10 || overlapY > Math.min(curRect.height, c.rect.height) * 0.55) continue;
        primaryDist = Math.max(1, c.rect.top >= curRect.bottom - 6 ? c.rect.top - curRect.bottom : dy);
        crossDist = overlapX > 8 ? Math.abs(dx) * 0.45 : Math.abs(dx) * 1.95;
        score = primaryDist * 1.15 + crossDist;
      } else if (dir === "up") {
        if (dy >= -10 || overlapY > Math.min(curRect.height, c.rect.height) * 0.55) continue;
        primaryDist = Math.max(1, c.rect.bottom <= curRect.top + 6 ? curRect.top - c.rect.bottom : -dy);
        crossDist = overlapX > 8 ? Math.abs(dx) * 0.45 : Math.abs(dx) * 1.95;
        score = primaryDist * 1.15 + crossDist;
      }

      if (score < bestScore) {
        bestScore = score;
        best = c;
      }
    }
    return best ? best.el : null;
  }

  function scrollPageOrCarouselOnEdge(dir) {
    const vh = window.innerHeight || 1080;
    if (dir === "down" || dir === "up") {
      const step = Math.round(vh * 0.46) * (dir === "down" ? 1 : -1);
      const scY = focusedEl ? findScrollableAncestor(focusedEl, "y") : null;
      if (scY) {
        scY.scrollTop += step;
      } else {
        window.scrollBy(0, step);
      }
      return true;
    }
    if ((dir === "right" || dir === "left") && focusedEl) {
      const scX = findScrollableAncestor(focusedEl, "x");
      if (scX) {
        scX.scrollLeft += Math.round(scX.clientWidth * 0.68) * (dir === "right" ? 1 : -1);
        return true;
      }
    }
    return false;
  }

  function handleSpatialDirection(dir, sendResponse) {
    if (window.location.href !== lastUrlHref) {
      lastUrlHref = window.location.href;
      if (focusedEl && !document.contains(focusedEl)) {
        focusedEl = null;
      }
    }

    const videoPlaying = isActiveFullscreenOrLargeVideo();
    // Under aktiv film/episode uten synlige spillerkontroller: Venstre/Høyre spoler direkte, Opp/Ned vekker spillerens HUD
    if (videoPlaying && !focusVisible) {
      if (dir === "left" || dir === "right") {
        sendResponse({
          handled: true,
          action: "trusted_key",
          key: dir === "left" ? "ArrowLeft" : "ArrowRight",
        });
        return false;
      }
      const vw = window.innerWidth || 1920;
      const vh = window.innerHeight || 1080;
      sendResponse({
        handled: true,
        action: "wake_player_controls",
        x: Math.round(vw * 0.5),
        y: Math.round(vh * 0.85),
      });
      return false;
    }

    const candidates = collectSpatialCandidates();
    if (!focusedEl || !document.contains(focusedEl) || !isElementCandidateUsable(focusedEl, window.innerWidth || 1920, window.innerHeight || 1080)) {
      const initEl = pickInitialCandidate(candidates, videoPlaying);
      if (initEl) {
        applySpatialFocus(initEl);
        sendResponse({ handled: true, action: "noop" });
        return false;
      }
      scrollPageOrCarouselOnEdge(dir);
      sendResponse({ handled: true, action: "noop" });
      return false;
    }

    const curRect = focusedEl.getBoundingClientRect();
    const nextEl = findBestDirectionalCandidate(curRect, dir, candidates);
    if (nextEl) {
      applySpatialFocus(nextEl);
      sendResponse({ handled: true, action: "noop" });
      return false;
    }

    // Ved kant (f.eks. nederste synlige rad på Netflix/Disney+/NRK): rull ned så neste rad lazy-loades, og fokuser den uten muse-hover!
    if (scrollPageOrCarouselOnEdge(dir)) {
      setTimeout(() => {
        const afterCands = collectSpatialCandidates();
        const freshRect = focusedEl && document.contains(focusedEl) ? focusedEl.getBoundingClientRect() : curRect;
        const revealed = findBestDirectionalCandidate(freshRect, dir, afterCands);
        if (revealed) {
          applySpatialFocus(revealed);
        } else {
          updateFocusFramePosition();
        }
      }, 95);
      sendResponse({ handled: true, action: "noop" });
      return false;
    }

    updateFocusFramePosition();
    sendResponse({ handled: true, action: "noop" });
    return false;
  }

  function clearChildren(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function syncGridFocus() {
    for (let r = 0; r < kbdRows.length; r += 1) {
      for (let c = 0; c < kbdRows[r].length; c += 1) {
        kbdRows[r][c].el.classList.toggle("is-focused", r === focusR && c === focusC);
      }
    }
  }

  function closeOverlay() {
    overlayState = "none";
    modalWrap.classList.add("hidden");
    kbdRows = [];
    wakeHud(currentMode === "pointer");
    syncAuthHintVisibility();
    if (currentMode === "spatial" && focusedEl) {
      updateFocusFramePosition();
    }
  }

  function buildServiceLogoSvg(svcId) {
    const NS = "http://www.w3.org/2000/svg";
    const mk = (tag, attrs) => {
      const el = document.createElementNS(NS, tag);
      Object.keys(attrs || {}).forEach((k) => el.setAttribute(k, String(attrs[k])));
      return el;
    };
    const svg = mk("svg", { viewBox: "0 0 64 64", width: "30", height: "30" });
    svg.style.cssText = "display:block;border-radius:8px;flex-shrink:0;";

    if (svcId === "nrk_tv") {
      svg.appendChild(mk("rect", { width: "64", height: "64", rx: "14", fill: "#001b36" }));
      svg.appendChild(
        mk("path", {
          fill: "#ffffff",
          d: "M6 43V21h10.2c3.8 0 6.5 2.7 6.5 6.5V43h-5.4V28c0-1.2-.9-2.1-2.1-2.1H11.4V43H6z",
        })
      );
      svg.appendChild(mk("rect", { x: "25.6", y: "21", width: "5.4", height: "22", rx: "0.7", fill: "#ffffff" }));
      svg.appendChild(mk("circle", { cx: "35.2", cy: "24.2", r: "3.2", fill: "#38bdf8" }));
      svg.appendChild(mk("rect", { x: "40.6", y: "21", width: "5.4", height: "22", rx: "0.7", fill: "#ffffff" }));
      svg.appendChild(mk("path", { fill: "#ffffff", d: "M52.3 21h6.1l-6.4 10.6L58.8 43h-6.2l-6.2-11.2L52.3 21z" }));
      return svg;
    }
    if (svcId === "netflix") {
      svg.appendChild(mk("rect", { width: "64", height: "64", rx: "14", fill: "#0b0b0d" }));
      svg.appendChild(mk("rect", { x: "16", y: "10", width: "9.2", height: "44", rx: "0.8", fill: "#B1060F" }));
      svg.appendChild(mk("rect", { x: "38.8", y: "10", width: "9.2", height: "44", rx: "0.8", fill: "#B1060F" }));
      svg.appendChild(mk("polygon", { points: "16,10 25.4,10 48,54 38.6,54", fill: "#E50914" }));
      return svg;
    }
    if (svcId === "prime_video") {
      svg.appendChild(mk("rect", { width: "64", height: "64", rx: "14", fill: "#051c2c" }));
      const t = mk("text", {
        x: "32",
        y: "31",
        "text-anchor": "middle",
        fill: "#ffffff",
        "font-family": "system-ui, sans-serif",
        "font-size": "15.5",
        "font-weight": "900",
      });
      t.textContent = "prime";
      svg.appendChild(t);
      svg.appendChild(
        mk("path", {
          d: "M12 39.5c9.2 7.2 26.2 7.4 37.2.6",
          fill: "none",
          stroke: "#00A8E1",
          "stroke-width": "3.2",
          "stroke-linecap": "round",
        })
      );
      svg.appendChild(
        mk("path", {
          d: "M44.8 37.2c3.2-.2 6.1.9 6.9 2.2.1 1.6-1.6 4.7-4.1 6.4",
          fill: "none",
          stroke: "#00A8E1",
          "stroke-width": "2.8",
          "stroke-linecap": "round",
          "stroke-linejoin": "round",
        })
      );
      return svg;
    }
    if (svcId === "disney_plus") {
      svg.appendChild(mk("rect", { width: "64", height: "64", rx: "14", fill: "#081d4a" }));
      svg.appendChild(
        mk("path", {
          d: "M9 30c6-14 31-16 42-2",
          fill: "none",
          stroke: "#38bdf8",
          "stroke-width": "2.4",
          "stroke-linecap": "round",
        })
      );
      const t = mk("text", {
        x: "27",
        y: "42",
        "text-anchor": "middle",
        fill: "#ffffff",
        "font-family": "Georgia, serif",
        "font-size": "14.5",
        "font-weight": "700",
        "font-style": "italic",
      });
      t.textContent = "Disney";
      svg.appendChild(t);
      svg.appendChild(
        mk("path", {
          d: "M52 29.5v8.5M47.8 33.8h8.5",
          fill: "none",
          stroke: "#7dd3fc",
          "stroke-width": "2.8",
          "stroke-linecap": "round",
        })
      );
      return svg;
    }
    if (svcId === "apple_tv") {
      svg.appendChild(mk("rect", { width: "64", height: "64", rx: "14", fill: "#121216" }));
      const g = mk("g", { transform: "translate(5, 19) scale(0.95)", fill: "#ffffff" });
      g.appendChild(
        mk("path", {
          d: "M18.71 19.5c-.83 1.24-1.71 2.45-3.05 2.47-1.34.03-1.77-.79-3.29-.79-1.53 0-2 .77-3.27.82-1.31.05-2.3-1.32-3.14-2.53C4.25 17 2.94 12.45 4.7 9.39c.87-1.52 2.43-2.48 4.12-2.51 1.28-.02 2.5.87 3.29.87.78 0 2.26-1.07 3.81-.91.65.03 2.47.26 3.64 1.98-.09.06-2.17 1.28-2.15 3.81.03 3.02 2.65 4.03 2.68 4.04-.03.07-.42 1.44-1.38 2.83z",
        })
      );
      g.appendChild(
        mk("path", {
          d: "M15.97 6.33c.64-.78 1.08-1.86.96-2.94-.93.04-2.06.62-2.72 1.4-.58.68-1.1 1.79-.96 2.84 1.04.08 2.08-.52 2.72-1.3z",
        })
      );
      svg.appendChild(g);
      const t = mk("text", {
        x: "43.5",
        y: "39.5",
        "text-anchor": "middle",
        fill: "#ffffff",
        "font-family": "system-ui, sans-serif",
        "font-size": "16.5",
        "font-weight": "800",
      });
      t.textContent = "tv+";
      svg.appendChild(t);
      return svg;
    }
    return null;
  }

  function openSwitcher() {
    overlayState = "switcher";
    syncAuthHintVisibility();
    clearChildren(panelEl);
    const head = document.createElement("div");
    head.className = "panel-head";
    head.textContent = "BYTT STRØMMETJENESTE ELLER NAVIGASJONSMODUS (Piler + OK • Tilbake lukker)";
    panelEl.appendChild(head);

    const rowEl = document.createElement("div");
    rowEl.className = "svc-row";
    const rowItems = [];
    SERVICES.forEach((sv) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "kbtn" + (sv.id === "home" ? " primary" : "");
      b.style.cssText = "display:flex;align-items:center;justify-content:center;gap:8px;padding:8px 8px;";
      const logoSvg = buildServiceLogoSvg(sv.id);
      if (logoSvg) b.appendChild(logoSvg);
      const lblSpan = document.createElement("span");
      lblSpan.textContent = sv.label;
      b.appendChild(lblSpan);
      const pick = () => {
        closeOverlay();
        if (sv.id === "home") {
          chrome.runtime.sendMessage({ type: "hud_go_home" });
          return { action: "go_home" };
        }
        chrome.runtime.sendMessage({ type: "hud_navigate", url: sv.url });
        return { action: "navigate", url: sv.url };
      };
      b.addEventListener("click", pick);
      rowEl.appendChild(b);
      rowItems.push({ el: b, onPick: pick });
    });
    panelEl.appendChild(rowEl);

    const navRowEl = document.createElement("div");
    navRowEl.className = "kbd-bottom";
    const toggleModeBtn = document.createElement("button");
    toggleModeBtn.type = "button";
    toggleModeBtn.className = "kbtn is-active";
    toggleModeBtn.textContent = currentMode === "spatial" ? "🎯 Modus: TV-Fokus (Bytt til Peker)" : "🖱️ Modus: Peker (Bytt til TV-Fokus)";
    const pickMode = () => {
      closeOverlay();
      chrome.runtime.sendMessage({ type: "hud_toggle_nav_mode" });
      return { action: "noop" };
    };
    toggleModeBtn.addEventListener("click", pickMode);

    const openAudioFromSw = document.createElement("button");
    openAudioFromSw.type = "button";
    openAudioFromSw.className = "kbtn";
    openAudioFromSw.textContent = "🔊 Lyd, Stemning & Rom";
    const pickAud = () => {
      openAudioMoodOverlay();
      return { action: "noop" };
    };
    openAudioFromSw.addEventListener("click", pickAud);

    const closeSwBtn = document.createElement("button");
    closeSwBtn.type = "button";
    closeSwBtn.className = "kbtn";
    closeSwBtn.textContent = "Lukk";
    const pickCloseSw = () => {
      closeOverlay();
      return { action: "noop" };
    };
    closeSwBtn.addEventListener("click", pickCloseSw);

    navRowEl.appendChild(toggleModeBtn);
    navRowEl.appendChild(openAudioFromSw);
    navRowEl.appendChild(closeSwBtn);
    panelEl.appendChild(navRowEl);

    kbdRows = [
      rowItems,
      [
        { el: toggleModeBtn, onPick: pickMode },
        { el: openAudioFromSw, onPick: pickAud },
        { el: closeSwBtn, onPick: pickCloseSw },
      ],
    ];
    focusR = 0;
    focusC = 0;
    syncGridFocus();
    modalWrap.classList.remove("hidden");
    hudPill.classList.remove("is-faded");
  }

  function renderAudioMoodPanel(state, keepR, keepC) {
    if (overlayState !== "audio") return;
    clearChildren(panelEl);
    const st = state && state.ok ? state : {};
    const curDsp = String(st.dsp_profile || "flat");
    const cLights = Boolean(st.cinema_lights);
    const cFx = Boolean(st.cinema_fx);
    const aMode = String(st.tv_audio_mode || "hdmi");
    const vol = typeof st.volume === "number" ? st.volume : 85;
    const muted = Boolean(st.muted);
    const lipsyncSec = typeof st.lipsync_delay_sec === "number" ? st.lipsync_delay_sec : 2.2;
    const trimMs = typeof st.airplay_trim_ms === "number" ? st.airplay_trim_ms : 0;
    const speakers = Array.isArray(st.speakers) ? st.speakers : [];

    const head = document.createElement("div");
    head.className = "panel-head";
    head.textContent = "🔊 LYD, STEMNING, EKSPLOSJONSMODUS & SYNKRON MULTI-ROM (Gul tast / Tilbake lukker)";
    panelEl.appendChild(head);

    const sendAct = (payload, rIdx, cIdx) => {
      chrome.runtime.sendMessage({ type: "hud_media_action", payload }, (nextSt) => {
        void chrome.runtime.lastError;
        if (nextSt && nextSt.ok && overlayState === "audio") {
          renderAudioMoodPanel(nextSt, rIdx, cIdx);
        }
      });
      return { action: "noop" };
    };

    const rowsOut = [];

    // 1. Lydeffekter / DSP-profiler
    const lbl1 = document.createElement("div");
    lbl1.className = "sec-lbl";
    lbl1.textContent = "Lydeffekter & Kino-EQ";
    panelEl.appendChild(lbl1);

    const dspSpecs = [
      { id: "action", label: "🎬 Action" },
      { id: "voice", label: "🗣️ Tale" },
      { id: "night", label: "🌙 Natt" },
      { id: "warm", label: "🔥 Varm" },
      { id: "bass", label: "🔊 Bass" },
      { id: "flat", label: "⚖️ Nøytral" },
    ];
    const dspRowEl = document.createElement("div");
    dspRowEl.className = "dsp-row";
    const dspRowItems = [];
    dspSpecs.forEach((d, cIdx) => {
      const isAct = curDsp === d.id;
      const b = document.createElement("button");
      b.type = "button";
      b.className = "kbtn" + (isAct ? " is-active" : "");
      b.textContent = (isAct ? "✓ " : "") + d.label;
      const pick = () => sendAct({ sub_action: "set_dsp", profile: d.id }, 0, cIdx);
      b.addEventListener("click", pick);
      dspRowEl.appendChild(b);
      dspRowItems.push({ el: b, onPick: pick });
    });
    panelEl.appendChild(dspRowEl);
    rowsOut.push(dspRowItems);

    // 2. Stemning, Eksplosjonsmodus, Volum & Synkron Multi-rom
    const lbl2 = document.createElement("div");
    lbl2.className = "sec-lbl";
    lbl2.textContent = "Stemning, Eksplosjonslys & Lydruting";
    panelEl.appendChild(lbl2);

    const fxRowEl = document.createElement("div");
    fxRowEl.className = "fx-row";
    const fxSpecs = [
      {
        label: "🔉 Vol −",
        cls: "",
        payload: { sub_action: "set_volume", delta: -5 },
      },
      {
        label: muted ? "🔇 Lyd av" : "🔊 Vol + (" + vol + "%)",
        cls: "",
        payload: { sub_action: "set_volume", delta: 5 },
      },
      {
        label: cLights ? "🕯️ Kinolys: På" : "🕯️ Kinolys: Av",
        cls: cLights ? "is-active" : "",
        payload: { sub_action: "set_cinema_lights", enabled: !cLights },
      },
      {
        label: cFx ? "💥 Eksplosjon: På" : "💥 Eksplosjon: Av",
        cls: cFx ? "is-active-fx" : "",
        payload: { sub_action: "set_cinema_fx", enabled: !cFx },
      },
      {
        label: aMode === "multiroom" ? "📡 Multi-rom: Synk" : "📺 Kun TV / BT",
        cls: aMode === "multiroom" ? "is-active" : "",
        payload: { sub_action: "set_audio_mode", mode: aMode === "multiroom" ? "hdmi" : "multiroom" },
      },
    ];
    const fxRowItems = [];
    fxSpecs.forEach((sp, cIdx) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "kbtn" + (sp.cls ? " " + sp.cls : "");
      b.textContent = sp.label;
      const pick = () => sendAct(sp.payload, 1, cIdx);
      b.addEventListener("click", pick);
      fxRowEl.appendChild(b);
      fxRowItems.push({ el: b, onPick: pick });
    });
    panelEl.appendChild(fxRowEl);
    rowsOut.push(fxRowItems);

    // 2b. Finjustering av Bilde-synk (Leppesynk mot AirPlay 2) & TV↔AirPlay Rom-synk når Multi-rom er på
    if (aMode === "multiroom") {
      const lblSync = document.createElement("div");
      lblSync.className = "sec-lbl";
      lblSync.textContent =
        "Synkronisering Multi-rom • Bilde-synk: " +
        lipsyncSec.toFixed(1) +
        " s • TV↔AirPlay trim: " +
        (trimMs >= 0 ? "+" : "") +
        trimMs +
        " ms";
      panelEl.appendChild(lblSync);

      const syncRowEl = document.createElement("div");
      syncRowEl.className = "fx-row";
      const syncRIdx = rowsOut.length;
      const syncSpecs = [
        {
          label: "🎬 Bilde-synk −0.1s",
          payload: { sub_action: "adjust_lipsync", delta_sec: -0.1 },
        },
        {
          label: "🎬 Bilde-synk +0.1s (" + lipsyncSec.toFixed(1) + "s)",
          payload: { sub_action: "adjust_lipsync", delta_sec: 0.1 },
        },
        {
          label: "📡 TV↔AirPlay −25ms",
          payload: { sub_action: "adjust_room_sync", delta_ms: -25 },
        },
        {
          label: "📡 TV↔AirPlay +25ms (" + (trimMs >= 0 ? "+" : "") + trimMs + "ms)",
          payload: { sub_action: "adjust_room_sync", delta_ms: 25 },
        },
      ];
      const syncRowItems = [];
      syncSpecs.forEach((sp, cIdx) => {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "kbtn";
        b.textContent = sp.label;
        const pick = () => sendAct(sp.payload, syncRIdx, cIdx);
        b.addEventListener("click", pick);
        syncRowEl.appendChild(b);
        syncRowItems.push({ el: b, onPick: pick });
      });
      panelEl.appendChild(syncRowEl);
      rowsOut.push(syncRowItems);
    }

    // 3. Synkrone AirPlay 2-, Bluetooth- og TV-høyttalere
    if (speakers.length > 0) {
      const lbl3 = document.createElement("div");
      lbl3.className = "sec-lbl";
      lbl3.textContent = "Høyttalere – AirPlay 2, Bluetooth & TV (trykk OK for å koble inn/ut synkront)";
      panelEl.appendChild(lbl3);

      for (let i = 0; i < speakers.length; i += 4) {
        const chunk = speakers.slice(i, i + 4);
        const sRowEl = document.createElement("div");
        sRowEl.className = "spk-row";
        const rIdx = rowsOut.length;
        const sRowItems = [];
        chunk.forEach((spk, cIdx) => {
          const sel = Boolean(spk.selected);
          const b = document.createElement("button");
          b.type = "button";
          b.className = "kbtn" + (sel ? " is-active" : "");
          const shortType = spk.type === "AirPlay 2" ? "AirPlay" : spk.type === "Bluetooth" ? "BT" : "TV";
          b.textContent = (sel ? "✓ " : "") + spk.name + " (" + shortType + ")";
          const pick = () =>
            sendAct(
              {
                sub_action: "toggle_speaker",
                speaker_id: spk.id,
                selected: !sel,
              },
              rIdx,
              cIdx
            );
          b.addEventListener("click", pick);
          sRowEl.appendChild(b);
          sRowItems.push({ el: b, onPick: pick });
        });
        panelEl.appendChild(sRowEl);
        rowsOut.push(sRowItems);
      }
    }

    // 4. Lukk-rad
    const closeRowEl = document.createElement("div");
    closeRowEl.className = "svc-row";
    const closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "kbtn primary";
    closeBtn.textContent = "Ferdig / Lukk";
    const pickClose = () => {
      closeOverlay();
      return { action: "noop" };
    };
    closeBtn.addEventListener("click", pickClose);
    closeRowEl.appendChild(closeBtn);
    panelEl.appendChild(closeRowEl);
    rowsOut.push([{ el: closeBtn, onPick: pickClose }]);

    kbdRows = rowsOut;
    focusR = typeof keepR === "number" ? Math.min(rowsOut.length - 1, Math.max(0, keepR)) : 0;
    focusC = typeof keepC === "number" ? Math.min(rowsOut[focusR].length - 1, Math.max(0, keepC)) : 0;
    syncGridFocus();
  }

  function openAudioMoodOverlay() {
    overlayState = "audio";
    kbdRows = [];
    clearChildren(panelEl);
    const loading = document.createElement("div");
    loading.className = "panel-head";
    loading.textContent = "Henter lyd-, stemnings- og høyttalerstatus...";
    panelEl.appendChild(loading);
    modalWrap.classList.remove("hidden");
    hudPill.classList.remove("is-faded");

    chrome.runtime.sendMessage({ type: "hud_get_media_state" }, (st) => {
      void chrome.runtime.lastError;
      if (overlayState === "audio") {
        renderAudioMoodPanel(st || { ok: false }, 0, 0);
      }
    });
  }

  function formatDeviceCodePretty(raw) {
    const c = String(raw || "").trim().toUpperCase();
    if (c.length === 6) return c.slice(0, 3) + "-" + c.slice(3);
    return c || "---";
  }

  function openKeyboard() {
    overlayState = "kbd";
    syncAuthHintVisibility();
    clearChildren(panelEl);
    const head = document.createElement("div");
    head.className = "panel-head";
    head.textContent = "📱 ENHETSINNLOGGING MED MOBIL (QR) & TV-SKJERMTASTATUR (Grønn tast / Tilbake lukker)";
    panelEl.appendChild(head);

    const splitWrap = document.createElement("div");
    splitWrap.className = "kbd-split";

    // Venstre kolonne: QR-kode + 6-tegns enhetskode for lynrask innlogging fra iPhone/mobil (Face ID / Nøkkelring / 2FA)
    const qrCard = document.createElement("div");
    qrCard.className = "qr-card";
    const qrTitle = document.createElement("div");
    qrTitle.style.cssText = "font-size:12px;font-weight:900;color:#a7f3d0;letter-spacing:0.04em;";
    qrTitle.textContent = "📱 LOGG INN FRA MOBIL";
    const qrSlot = document.createElement("div");
    qrSlot.style.cssText = "min-height:136px;display:flex;align-items:center;justify-content:center;";
    const qrWait = document.createElement("div");
    qrWait.className = "qr-sub";
    qrWait.textContent = "Henter QR-kode...";
    qrSlot.appendChild(qrWait);
    const qrCodeBadge = document.createElement("div");
    qrCodeBadge.className = "qr-code-badge";
    qrCodeBadge.textContent = "------";
    const qrHelp = document.createElement("div");
    qrHelp.className = "qr-sub";
    qrHelp.textContent = "Skann med kamera på iPhone/mobil for Face ID, passord & 2FA-kode";
    qrCard.appendChild(qrTitle);
    qrCard.appendChild(qrSlot);
    qrCard.appendChild(qrCodeBadge);
    qrCard.appendChild(qrHelp);
    splitWrap.appendChild(qrCard);

    chrome.runtime.sendMessage({ type: "hud_get_media_state" }, (st) => {
      void chrome.runtime.lastError;
      if (overlayState !== "kbd") return;
      clearChildren(qrSlot);
      const loginUrl = st && st.device_login_url ? String(st.device_login_url) : "";
      const codeRaw = st && st.device_login_code ? String(st.device_login_code) : "";
      qrCodeBadge.textContent = formatDeviceCodePretty(codeRaw);
      if (loginUrl && typeof window.__midioBuildQrSvgElement === "function") {
        const svgEl = window.__midioBuildQrSvgElement(loginUrl, 134);
        if (svgEl) {
          qrSlot.appendChild(svgEl);
        }
      }
      if (st && st.device_login_host) {
        qrHelp.textContent = "Skann med mobilkamera • eller åpne " + st.device_login_host;
      }
    });

    // Høyre kolonne: TV-skjermtastatur + Passkey-hurtigvalg
    const kbdPane = document.createElement("div");
    const charRows = kbdSymbols
      ? [
          ["1", "2", "3", "4", "5", "6", "7", "8", "9", "0", "@"],
          ["!", "?", "#", "$", "%", "&", "*", "+", "-", "_", "="],
          ["/", ":", ";", "(", ")", "[", "]", "{", "}", "<", ">"],
          [".", ",", "'", "\"", "~", "^", "|", "\\", "`", "§", "€"],
        ]
      : [
          ["1", "2", "3", "4", "5", "6", "7", "8", "9", "0", "@"],
          ["q", "w", "e", "r", "t", "y", "u", "i", "o", "p", "å"],
          ["a", "s", "d", "f", "g", "h", "j", "k", "l", "ø", "æ"],
          ["z", "x", "c", "v", "b", "n", "m", ".", "-", "_", "!"],
        ];

    kbdRows = [];
    charRows.forEach((chars) => {
      const rDiv = document.createElement("div");
      rDiv.className = "kbd-row";
      const rList = [];
      chars.forEach((ch) => {
        const disp = !kbdSymbols && kbdUpper ? ch.toUpperCase() : ch;
        const b = document.createElement("button");
        b.type = "button";
        b.className = "kbtn";
        b.textContent = disp;
        const pick = () => ({ action: "insert_text", text: disp });
        b.addEventListener("click", () => {
          chrome.runtime.sendMessage({ type: "hud_insert_text", text: disp });
        });
        rDiv.appendChild(b);
        rList.push({ el: b, onPick: pick });
      });
      kbdPane.appendChild(rDiv);
      kbdRows.push(rList);
    });

    const botDiv = document.createElement("div");
    botDiv.className = "kbd-bottom";
    const botSpecs = [
      {
        label: kbdUpper ? "⇧ A→a" : "⇧ a→A",
        cls: kbdUpper ? "is-active" : "",
        onPick: () => {
          kbdSymbols = false;
          kbdUpper = !kbdUpper;
          openKeyboard();
          focusR = 4;
          focusC = 0;
          syncGridFocus();
          return { action: "noop" };
        },
      },
      {
        label: kbdSymbols ? "ABC" : "?!#",
        cls: kbdSymbols ? "is-active" : "",
        onPick: () => {
          kbdSymbols = !kbdSymbols;
          openKeyboard();
          focusR = 4;
          focusC = 1;
          syncGridFocus();
          return { action: "noop" };
        },
      },
      {
        label: "␣ Mellomrom",
        cls: "",
        onPick: () => ({ action: "insert_text", text: " " }),
      },
      {
        label: "🔑 Passkey",
        cls: "",
        onPick: () => {
          closeOverlay();
          chrome.runtime.sendMessage({ type: "hud_trigger_passkey" });
          return { action: "noop" };
        },
      },
      {
        label: "⌫ Slett",
        cls: "",
        onPick: () => ({ action: "backspace" }),
      },
      {
        label: "⏎ Enter",
        cls: "primary",
        onPick: () => {
          closeOverlay();
          return { action: "enter" };
        },
      },
      {
        label: "Lukk",
        cls: "",
        onPick: () => {
          closeOverlay();
          return { action: "noop" };
        },
      },
    ];
    const botList = [];
    botSpecs.forEach((sp) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "kbtn" + (sp.cls ? " " + sp.cls : "");
      b.textContent = sp.label;
      b.addEventListener("click", () => {
        const res = sp.onPick();
        if (res && res.action === "insert_text") {
          chrome.runtime.sendMessage({ type: "hud_insert_text", text: res.text });
        } else if (res && res.action === "backspace") {
          chrome.runtime.sendMessage({ type: "hud_key", key: "Backspace" });
        } else if (res && res.action === "enter") {
          chrome.runtime.sendMessage({ type: "hud_key", key: "Enter" });
        }
      });
      botDiv.appendChild(b);
      botList.push({ el: b, onPick: sp.onPick });
    });
    kbdPane.appendChild(botDiv);
    kbdRows.push(botList);

    splitWrap.appendChild(kbdPane);
    panelEl.appendChild(splitWrap);

    focusR = 1;
    focusC = 0;
    syncGridFocus();
    modalWrap.classList.remove("hidden");
    hudPill.classList.remove("is-faded");
  }

  // Auto-marker første profilkort/filmkort (og «Spill av» ved filmdetalj-modal), uten å skanne hele DOM-treet i bakgrunnen når fokus allerede er gyldig!
  let lastSeenModalEl = null;
  let lastAutoFocusHref = "";
  function syncAutoSpatialFocus() {
    if (currentMode !== "spatial" || overlayState !== "none" || isActiveFullscreenOrLargeVideo()) return;
    const hrefNow = window.location.href;
    const hasConnectedFocus = Boolean(focusedEl && document.contains(focusedEl));
    const quickModalProbe = document.querySelector(
      "[aria-modal='true'], [role='dialog'], .previewModal--container, .previewModal--wrapper, [data-uia='preview-modal-container']"
    );
    // 0-CPU hurtigutgang når verken URL, modal-tilstand eller gyldig fokus har endret seg
    if (hasConnectedFocus && hrefNow === lastAutoFocusHref && Boolean(quickModalProbe) === Boolean(lastSeenModalEl)) {
      return;
    }
    lastAutoFocusHref = hrefNow;
    const modalNow = quickModalProbe ? findActiveModalScope() : null;
    if (modalNow && modalNow !== lastSeenModalEl) {
      lastSeenModalEl = modalNow;
      const playOrFirst = pickInitialCandidate(collectSpatialCandidates(), false);
      if (playOrFirst) applySpatialFocus(playOrFirst);
      return;
    }
    if (!modalNow && lastSeenModalEl) {
      lastSeenModalEl = null;
    }
    if (!hasConnectedFocus) {
      const first = pickInitialCandidate(collectSpatialCandidates(), false);
      if (first) applySpatialFocus(first);
    }
  }
  setTimeout(syncAutoSpatialFocus, 600);
  setInterval(syncAutoSpatialFocus, 1200);

  wakeHud(false);

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (!msg || typeof msg !== "object") return false;

    if (msg.type === "get_viewport") {
      sendResponse({ vw: window.innerWidth || 1920, vh: window.innerHeight || 1080 });
      return false;
    }

    if (msg.type === "get_overlay_state") {
      sendResponse({ overlayState });
      return false;
    }

    if (msg.type === "open_device_login_overlay") {
      openKeyboard();
      sendResponse({ ok: true });
      return false;
    }

    if (msg.type === "get_subframe_offset") {
      const wantHost = String(msg.host || "").toLowerCase();
      const iframes = Array.from(document.querySelectorAll("iframe"));
      let best = null;
      let bestArea = 0;
      for (let i = 0; i < iframes.length; i += 1) {
        const fr = iframes[i];
        const st = window.getComputedStyle(fr);
        if (!st || st.display === "none" || st.visibility === "hidden" || parseFloat(st.opacity || "1") <= 0.05) {
          continue;
        }
        const r = fr.getBoundingClientRect();
        if (r.width < 120 || r.height < 100) continue;
        const src = String(fr.getAttribute("src") || "").toLowerCase();
        const hostMatch = Boolean(wantHost && src.includes(wantHost));
        const area = r.width * r.height + (hostMatch ? 10000000 : 0);
        if (area > bestArea) {
          bestArea = area;
          best = r;
        }
      }
      if (best) {
        sendResponse({
          found: true,
          left: best.left,
          top: best.top,
          width: best.width,
          height: best.height,
        });
      } else {
        sendResponse({ found: false });
      }
      return false;
    }

    if (msg.type === "webauthn_modal_state") {
      webauthnModalActive = Boolean(msg.active);
      if (webauthnModalActive && overlayState !== "none") {
        closeOverlay();
      }
      syncAuthHintVisibility();
      sendResponse({ ok: true });
      return false;
    }

    if (msg.type === "auth_notice") {
      transientAuthNotice = String(msg.text || "");
      if (authNoticeTimer) clearTimeout(authNoticeTimer);
      syncAuthHintVisibility();
      authNoticeTimer = setTimeout(() => {
        transientAuthNotice = "";
        syncAuthHintVisibility();
      }, 8500);
      sendResponse({ ok: true });
      return false;
    }

    if (msg.type === "auth_state_update") {
      activeAuthStage = String(msg.stage || "");
      syncAuthHintVisibility();
      sendResponse({ ok: true });
      return false;
    }

    if (msg.type === "device_login_applied") {
      if (overlayState === "kbd") {
        closeOverlay();
      }
      sendResponse({ ok: true });
      return false;
    }

    if (msg.type === "focus_player_controls") {
      const cands = collectSpatialCandidates();
      const ctrl = pickInitialCandidate(cands, true);
      if (ctrl) {
        applySpatialFocus(ctrl);
        sendResponse({ ok: true });
        return false;
      }
      sendResponse({ ok: false });
      return false;
    }

    if (msg.type === "pointer_update") {
      cursorEl.style.left = msg.x + "px";
      cursorEl.style.top = msg.y + "px";
      wakeHud(true);
      sendResponse({ ok: true });
      return false;
    }

    if (msg.type === "pointer_clicked") {
      if (msg.showReticle) {
        cursorEl.classList.add("is-clicking");
        setTimeout(() => cursorEl.classList.remove("is-clicking"), 140);
      } else {
        focusFrameEl.classList.add("is-clicking");
        setTimeout(() => focusFrameEl.classList.remove("is-clicking"), 140);
      }
      const r = setTimeout(() => {
        const modalNow = findActiveModalScope();
        const lostFocus =
          !focusedEl ||
          !document.contains(focusedEl) ||
          (modalNow && !modalNow.contains(focusedEl)) ||
          !isElementCandidateUsable(focusedEl, window.innerWidth || 1920, window.innerHeight || 1080);
        if (currentMode === "spatial" && lostFocus && !isActiveFullscreenOrLargeVideo()) {
          const cands = collectSpatialCandidates();
          const nextFirst = pickInitialCandidate(cands, false);
          if (nextFirst) applySpatialFocus(nextFirst);
          else {
            focusedEl = null;
            focusFrameEl.classList.add("is-hidden");
          }
        } else if (currentMode === "spatial" && focusedEl) {
          updateFocusFramePosition();
        }
        const act = document.activeElement;
        const tag = act && act.tagName ? act.tagName.toLowerCase() : "";
        const tp = act && act.type ? String(act.type).toLowerCase() : "text";
        const isEditable =
          (act && act.isContentEditable) ||
          tag === "textarea" ||
          (tag === "input" && !["button", "submit", "checkbox", "radio", "range"].includes(tp));
        if (isEditable && overlayState === "none") {
          openKeyboard();
        }
      }, 280);
      void r;
      sendResponse({ ok: true });
      return false;
    }

    if (msg.type === "mode_changed") {
      currentMode = msg.mode === "pointer" ? "pointer" : "spatial";
      if (currentMode === "pointer") {
        focusFrameEl.classList.add("is-hidden");
        focusVisible = false;
        cursorEl.style.left = (msg.x || 960) + "px";
        cursorEl.style.top = (msg.y || 520) + "px";
        wakeHud(true);
      } else {
        wakeHud(false);
        const cands = collectSpatialCandidates();
        const target = (focusedEl && document.contains(focusedEl) ? focusedEl : null) || pickInitialCandidate(cands, false);
        if (target) applySpatialFocus(target);
      }
      sendResponse({ ok: true });
      return false;
    }

    if (msg.type === "cec_key") {
      const k = msg.key;
      if (msg.mode) {
        currentMode = msg.mode === "pointer" ? "pointer" : "spatial";
      }

      if (k === "f_green") {
        if (overlayState === "kbd") closeOverlay();
        else openKeyboard();
        sendResponse({ handled: true, action: "noop" });
        return false;
      }
      if (k === "f_yellow") {
        if (overlayState === "audio") closeOverlay();
        else openAudioMoodOverlay();
        sendResponse({ handled: true, action: "noop" });
        return false;
      }
      if (k === "f_blue") {
        if (overlayState === "switcher") closeOverlay();
        else openSwitcher();
        sendResponse({ handled: true, action: "noop" });
        return false;
      }

      if (overlayState !== "none") {
        if (k === "back") {
          closeOverlay();
          sendResponse({ handled: true, action: "noop" });
          return false;
        }
        if (kbdRows.length === 0) {
          sendResponse({ handled: true, action: "noop" });
          return false;
        }
        if (k === "up") {
          const prevLen = kbdRows[focusR].length;
          focusR = (focusR - 1 + kbdRows.length) % kbdRows.length;
          focusC = Math.min(kbdRows[focusR].length - 1, Math.round((focusC / Math.max(1, prevLen - 1)) * Math.max(0, kbdRows[focusR].length - 1)));
          syncGridFocus();
          sendResponse({ handled: true, action: "noop" });
          return false;
        }
        if (k === "down") {
          const prevLen = kbdRows[focusR].length;
          focusR = (focusR + 1) % kbdRows.length;
          focusC = Math.min(kbdRows[focusR].length - 1, Math.round((focusC / Math.max(1, prevLen - 1)) * Math.max(0, kbdRows[focusR].length - 1)));
          syncGridFocus();
          sendResponse({ handled: true, action: "noop" });
          return false;
        }
        if (k === "left") {
          focusC = (focusC - 1 + kbdRows[focusR].length) % kbdRows[focusR].length;
          syncGridFocus();
          sendResponse({ handled: true, action: "noop" });
          return false;
        }
        if (k === "right") {
          focusC = (focusC + 1) % kbdRows[focusR].length;
          syncGridFocus();
          sendResponse({ handled: true, action: "noop" });
          return false;
        }
        if (k === "select") {
          const item = kbdRows[focusR] && kbdRows[focusR][focusC];
          const res = item && item.onPick ? item.onPick() : null;
          sendResponse({ handled: true, ...(res || { action: "noop" }) });
          return false;
        }
        if (k.startsWith("num_") && k.length === 5 && overlayState === "kbd") {
          sendResponse({ handled: true, action: "insert_text", text: k.slice(4) });
          return false;
        }
      }

      // 10-Fots Romlig TV-Fokus (kort-til-kort navigering)
      if (currentMode === "spatial") {
        if (k === "up" || k === "down" || k === "left" || k === "right") {
          return handleSpatialDirection(k, sendResponse);
        }

        if (k === "select") {
          const videoPlaying = isActiveFullscreenOrLargeVideo();
          if (videoPlaying && !focusVisible) {
            const vw = window.innerWidth || 1920;
            const vh = window.innerHeight || 1080;
            sendResponse({
              handled: true,
              action: "wake_player_controls",
              x: Math.round(vw * 0.5),
              y: Math.round(vh * 0.85),
            });
            return false;
          }
          if (!focusedEl || !document.contains(focusedEl)) {
            const initEl = pickInitialCandidate(collectSpatialCandidates(), videoPlaying);
            if (initEl) applySpatialFocus(initEl);
          }
          if (focusedEl && document.contains(focusedEl)) {
            const directAct = resolveDirectStreamingAction(focusedEl);
            if (directAct && directAct.directUrl) {
              focusFrameEl.classList.add("is-clicking");
              setTimeout(() => focusFrameEl.classList.remove("is-clicking"), 160);
              sendResponse({ handled: true, action: "navigate", url: directAct.directUrl });
              return false;
            }
            try {
              focusedEl.focus({ preventScroll: true });
            } catch (_e) {}
            const prevHref = window.location.href;
            const hadModalBefore = Boolean(findActiveModalScope());
            if (directAct && directAct.fallbackUrl) {
              const fbUrl = directAct.fallbackUrl;
              setTimeout(() => {
                const modalOpened = !hadModalBefore && Boolean(findActiveModalScope());
                if (
                  window.location.href === prevHref &&
                  !modalOpened &&
                  !isActiveFullscreenOrLargeVideo() &&
                  overlayState === "none"
                ) {
                  window.location.assign(fbUrl);
                }
              }, 360);
            }
          }
          const pos = updateFocusFramePosition();
          if (pos) {
            scheduleFocusAutoHideIfVideo();
            sendResponse({ handled: true, action: "click_at", x: pos.cx, y: pos.cy });
            return false;
          }
        }

        if (k === "back") {
          if (document.fullscreenElement) {
            sendResponse({ handled: true, action: "trusted_key", key: "Escape" });
            return false;
          }
          const activeModal = findActiveModalScope();
          if (activeModal) {
            const closeBtn = activeModal.querySelector(
              "[data-uia='previewModal-closebtn'], button[aria-label*='Lukk'], button[aria-label*='lukk'], button[aria-label*='Close'], button[aria-label*='close']"
            );
            if (closeBtn) {
              const r = closeBtn.getBoundingClientRect();
              if (r.width >= 12 && r.height >= 12) {
                sendResponse({
                  handled: true,
                  action: "click_at",
                  x: Math.round(r.left + r.width * 0.5),
                  y: Math.round(r.top + r.height * 0.5),
                });
                return false;
              }
            }
            sendResponse({ handled: true, action: "trusted_key", key: "Escape" });
            return false;
          }
          // Hvis strømmespilleren har en eksplisitt «Tilbake»-knapp på /watch-siden, klikk den eller bruk nettleser-tilbake
          const watchBackBtn = document.querySelector(
            "[data-uia='control-nav-back'], button[aria-label='Tilbake til bla gjennom'], button[aria-label='Back to Browse']"
          );
          if (watchBackBtn) {
            const wr = watchBackBtn.getBoundingClientRect();
            if (wr.width >= 14 && wr.height >= 14) {
              sendResponse({
                handled: true,
                action: "click_at",
                x: Math.round(wr.left + wr.width * 0.5),
                y: Math.round(wr.top + wr.height * 0.5),
              });
              return false;
            }
          }
          if (window.history.length > 1) {
            sendResponse({ handled: true, action: "go_back" });
          } else {
            sendResponse({ handled: true, action: "go_home" });
          }
          return false;
        }
      }

      sendResponse({
        handled: false,
        isFullscreen: Boolean(document.fullscreenElement),
      });
      return false;
    }

    return false;
  });

  // Hold MV3 bakgrunns-worker (og HDMI-CEC SSE-strømmen) 100 % våken gjennom hele episoden/filmen
  let keepAlivePort = null;
  function ensureKeepAlivePort() {
    if (keepAlivePort) return;
    try {
      keepAlivePort = chrome.runtime.connect({ name: "midio-tv-keepalive" });
      keepAlivePort.onDisconnect.addListener(() => {
        void chrome.runtime.lastError;
        keepAlivePort = null;
      });
    } catch (_e) {
      keepAlivePort = null;
    }
  }
  ensureKeepAlivePort();
  setInterval(() => {
    ensureKeepAlivePort();
    if (keepAlivePort) {
      try {
        keepAlivePort.postMessage({ t: Date.now() });
      } catch (_e) {
        keepAlivePort = null;
      }
    }
  }, 20000);
})();

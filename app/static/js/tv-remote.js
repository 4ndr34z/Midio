/**
 * Midio 10-Foot Interactive TV Remote Engine (tv-remote.js)
 * Gir 100 % tilgang til hele Midio-webappen fra TV-fjernkontroll (HDMI-CEC, USB/BT-fjernkontroll og tastatur):
 * - 2D romlig pilnavigasjon med kontekst-lås i åpne modaler og skuffer
 * - Innebygd norsk skjermtastatur (A–Å + talltastatur for PIN)
 * - Fjernkontrollvennlig <select>-velger og glidebryter-justering (volum, spoling, 10-bånds EQ)
 * - Fargetast-snarveier (Rød: Spiller nå, Grønn: Høyttalere, Gul: Lyd & EQ, Blå: Hurtigsøk)
 * - Sanntids long-poll mot /api/player/tv/remote-events med deduplisering mot kjerne-evdev
 */
(function () {
  "use strict";

  const FOCUSABLE_SELECTOR = [
    "button:not([disabled])",
    "a[href]",
    "input:not([disabled]):not([type='hidden']):not([type='file'])",
    "select:not([disabled])",
    "textarea:not([disabled])",
    "summary",
    "[role='button']:not([aria-disabled='true'])",
    "[role='tab']:not([aria-disabled='true'])",
    "[tabindex]:not([tabindex='-1']):not([disabled])",
  ].join(",");

  const LAYER_PRIORITY_IDS = [
    "tv-vkbd-overlay",
    "tv-select-overlay",
    "customize-home-modal",
    "login-modal",
    "help-guide-modal",
    "global-search-modal",
    "theme-picker-modal",
    "intercom-modal",
    "track-history-modal",
    "mic-sync-modal",
    "audiobook-detail-modal",
    "movie-detail-modal",
    "admin-modal",
    "fullscreen-player-modal",
    "speakers-popover",
    "sound-popover",
    "fleet-popover",
    "quick-prefs-popover",
  ];

  const params = new URLSearchParams(window.location.search || "");
  const isTvKiosk = params.get("tv_kiosk") === "1";
  const wantInitialRemote = isTvKiosk || params.get("tv_remote") === "1";

  let enabled = false;
  let currentEl = null;
  let editingSliderEl = null;
  let sliderBadgeEl = null;
  let hintBarEl = null;
  let vkbdOverlayEl = null;
  let vkbdTargetInput = null;
  let vkbdUppercase = false;
  let vkbdNumericOnly = false;
  let selectOverlayEl = null;
  let lastActiveLayerId = "root";
  const returnFocusStack = [];

  // 1-til-1 tvilling-deduplisering mellom Wayland kjerne-evdev (dom) og midio-hostd SSE (cec),
  // samt sperre mot falsk 500 ms kjerne-autorepeat på enkeltklikk fra HDMI-CEC fjernkontroll
  const crossTwinPending = new Map(); // cmd -> { source: string, count: number, ts: number }
  const domHeldSince = new Map(); // cmd -> performance.now() ved første fysiske keydown
  const domLastRepeatTs = new Map(); // cmd -> performance.now() ved forrige godkjente repeat

  let pollAbortCtrl = null;
  let pollRunning = false;
  let remoteEventSource = null;
  let remoteSeq = 0;
  let autoTabTimer = null;

  const TV_ZOOM_STEPS = [100, 118, 132, 146];
  const TV_ZOOM_STORAGE_KEY = "midio_tv_kiosk_zoom_pct";

  function applyStoredTvZoom(deltaStep) {
    if (!isTvKiosk) return 118;
    let cur = 118;
    try {
      const saved = parseInt(window.localStorage.getItem(TV_ZOOM_STORAGE_KEY) || "118", 10);
      if (TV_ZOOM_STEPS.includes(saved)) cur = saved;
    } catch (_e) {
      // Ignorer
    }
    if (typeof deltaStep === "number" && deltaStep !== 0) {
      const idx = Math.max(0, Math.min(TV_ZOOM_STEPS.length - 1, TV_ZOOM_STEPS.indexOf(cur) + deltaStep));
      cur = TV_ZOOM_STEPS[idx];
      try {
        window.localStorage.setItem(TV_ZOOM_STORAGE_KEY, String(cur));
      } catch (_e) {
        // Ignorer
      }
    }
    document.documentElement.style.setProperty("--midio-tv-zoom", cur + "%");
    const zoomLbl = document.getElementById("tv-kiosk-zoom-label");
    if (zoomLbl) zoomLbl.textContent = cur + "%";
    return cur;
  }

  function isEnglish() {
    const htmlLang = (document.documentElement.getAttribute("lang") || "").toLowerCase();
    return htmlLang.startsWith("en");
  }

  function tx(nb, en) {
    return isEnglish() ? en : nb;
  }

  function getCsrfToken() {
    const meta = document.querySelector("meta[name='csrf-token']");
    if (meta && meta.content) return meta.content;
    const inp = document.querySelector("input[name='csrf_token']");
    return inp ? inp.value : "";
  }

  function isElementVisible(el) {
    if (!el || !el.isConnected) return false;
    if (el.offsetWidth < 6 || el.offsetHeight < 6) return false;
    if (el.closest(".hidden, [hidden], [aria-hidden='true']")) return false;
    const closedDetails = el.closest("details:not([open])");
    if (closedDetails) {
      const sum = closedDetails.querySelector(":scope > summary");
      if (el !== sum && (!sum || !sum.contains(el))) return false;
    }
    return true;
  }

  function getActiveFocusRoot() {
    for (let i = 0; i < LAYER_PRIORITY_IDS.length; i += 1) {
      const id = LAYER_PRIORITY_IDS[i];
      const el = document.getElementById(id);
      if (el && isElementVisible(el)) {
        return { id, root: el };
      }
    }
    const genericDialogs = document.querySelectorAll("[role='dialog'][aria-modal='true']");
    for (let i = genericDialogs.length - 1; i >= 0; i -= 1) {
      const dlg = genericDialogs[i];
      if (isElementVisible(dlg)) {
        return { id: dlg.id || "dialog", root: dlg };
      }
    }
    return { id: "root", root: document.body };
  }

  function getCardContainer(el) {
    if (!el || !el.closest) return null;
    return el.closest(
      ".tv-media-card, .station-card, [data-book-uid], .spatial-showcase-card, .podcast-feed-card, .spatial-fav-item"
    );
  }

  function getNavigationRect(el) {
    const card = getCardContainer(el);
    if (card && isElementVisible(card)) {
      // Dersom kortet har flere synlige primærknapper ved siden av hverandre (f.eks. Lydbok: Spill + Kapitler, eller NRK + ⟲),
      // bruk selve knappens rektangel slik at Venstre/Høyre mellom de to knappene i kortet fungerer naturlig.
      const innerBtns = card.querySelectorAll("button:not([disabled]):not([data-tv-secondary]):not([data-tv-ignore])");
      let visCount = 0;
      for (let i = 0; i < innerBtns.length; i += 1) {
        if (isElementVisible(innerBtns[i])) visCount += 1;
        if (visCount > 1) return el.getBoundingClientRect();
      }
      return card.getBoundingClientRect();
    }
    return el.getBoundingClientRect();
  }

  function getFocusableCandidates(rootEl) {
    const scope = rootEl || document.body;
    const raw = scope.querySelectorAll(FOCUSABLE_SELECTOR);
    const list = [];
    for (let i = 0; i < raw.length; i += 1) {
      const el = raw[i];
      if (el.hasAttribute("data-tv-ignore") || el.hasAttribute("data-tv-secondary")) continue;
      // Unngå dobbeltfokus på små dekorative underknapper inne i kort som selv er en klikkbar role="button" (f.eks. Kilder på Hjem-siden)
      const outerRoleBtn = el.parentElement?.closest("[role='button'][tabindex='0']");
      if (outerRoleBtn && outerRoleBtn !== el && scope.contains(outerRoleBtn) && isElementVisible(outerRoleBtn)) {
        continue;
      }
      if (!isElementVisible(el)) continue;
      list.push(el);
    }
    return list;
  }

  function clearVisualFocus() {
    document.querySelectorAll(".tv-remote-focused, .tv-card-focused, .tv-slider-editing").forEach((node) => {
      node.classList.remove("tv-remote-focused", "tv-card-focused", "tv-slider-editing");
    });
  }

  function updateSliderBadge() {
    if (!editingSliderEl || !editingSliderEl.isConnected) {
      if (sliderBadgeEl) sliderBadgeEl.classList.add("hidden");
      return;
    }
    if (!sliderBadgeEl) {
      sliderBadgeEl = document.createElement("div");
      sliderBadgeEl.id = "tv-slider-live-badge";
      sliderBadgeEl.setAttribute("data-tv-ignore", "1");
      sliderBadgeEl.className =
        "fixed top-4 left-1/2 z-[120] -translate-x-1/2 rounded-full border border-emerald-400/60 bg-zinc-950/95 px-4 py-2 text-xs font-extrabold text-emerald-200 shadow-2xl";
      document.body.appendChild(sliderBadgeEl);
    }
    const min = parseFloat(editingSliderEl.min || "0");
    const max = parseFloat(editingSliderEl.max || "100");
    const val = parseFloat(editingSliderEl.value || "0");
    const pct = max > min ? Math.round(((val - min) / (max - min)) * 100) : 0;
    const aria =
      editingSliderEl.getAttribute("aria-label") ||
      editingSliderEl.getAttribute("title") ||
      tx("Justerer verdi", "Adjusting value");
    sliderBadgeEl.textContent =
      aria + ": " + (Number.isInteger(val) ? String(val) : val.toFixed(1)) + " (" + pct + "%)  •  " +
      tx("Piler justerer • OK/Tilbake ferdig", "Arrows adjust • OK/Back done");
    sliderBadgeEl.classList.remove("hidden");
  }

  function exitSliderEdit() {
    if (editingSliderEl) {
      editingSliderEl.classList.remove("tv-slider-editing");
      editingSliderEl = null;
    }
    if (sliderBadgeEl) sliderBadgeEl.classList.add("hidden");
  }

  function scrollFocusedIntoComfortableView(el) {
    if (!el) return;
    const targetBox = getCardContainer(el) || el;
    const rect = targetBox.getBoundingClientRect();
    const headerEl = document.getElementById("midio-top-header-pill");
    if (headerEl && headerEl.contains(el)) {
      return;
    }

    // Finn nærmeste rullbare indre container (modaler / skuffer)
    let scrollParent = targetBox.parentElement;
    while (scrollParent && scrollParent !== document.body && scrollParent !== document.documentElement) {
      if (scrollParent.scrollHeight > scrollParent.clientHeight + 8) {
        const st = window.getComputedStyle(scrollParent);
        if (st.overflowY === "auto" || st.overflowY === "scroll") {
          const pRect = scrollParent.getBoundingClientRect();
          const pComfortTop = pRect.top + pRect.height * 0.22;
          const pComfortBot = pRect.top + pRect.height * 0.76;
          if (rect.top < pComfortTop) {
            scrollParent.scrollTop += rect.top - pComfortTop;
          } else if (rect.bottom > pComfortBot) {
            scrollParent.scrollTop += rect.bottom - pComfortBot;
          }
          return;
        }
      }
      scrollParent = scrollParent.parentElement;
    }

    // Komfortsone midt på TV-skjermen (24%–68% av høyden) for vanlige rader, og full plakatvisning for høye filmkort!
    const vh = window.innerHeight;
    const headerBottom = headerEl ? Math.max(82, Math.round(headerEl.getBoundingClientRect().bottom + 14)) : 90;
    const footerTop = vh - 56;
    const comfortTop = Math.max(headerBottom, Math.round(vh * 0.22));
    const comfortBottom = Math.min(footerTop, Math.round(vh * 0.72));

    if (rect.height > comfortBottom - comfortTop - 16) {
      // Høye filmplakatkort (~550 px på 800 px skalert viewport): ankres rent rett under topplinjen så hele plakaten + knappen synes
      if (rect.top < headerBottom || rect.bottom > footerTop) {
        window.scrollBy(0, rect.top - headerBottom);
      }
      return;
    }

    if (rect.top < comfortTop) {
      window.scrollBy(0, rect.top - comfortTop);
    } else if (rect.bottom > comfortBottom) {
      window.scrollBy(0, rect.bottom - comfortBottom);
    }
  }

  function maybeAutoPreviewTab(el) {
    if (autoTabTimer) {
      clearTimeout(autoTabTimer);
      autoTabTimer = null;
    }
    if (!el) return;
    const isMainTab = el.classList.contains("main-view-tab") && !el.classList.contains("is-active");
    const isSubTab =
      (el.classList.contains("tv-subtab-btn") || el.getAttribute("role") === "tab") &&
      el.getAttribute("aria-selected") !== "true";
    if (!isMainTab && !isSubTab) return;

    autoTabTimer = setTimeout(() => {
      if (!enabled || currentEl !== el || !isElementVisible(el)) return;
      el.click();
      // Behold fokuset stødig på faneknappen etter forhåndsvisning så Venstre/Høyre fortsetter langs fanelinjen
      clearVisualFocus();
      currentEl = el;
      el.classList.add("tv-remote-focused");
    }, 95);
  }

  function setFocusElement(el, opts) {
    const options = opts || {};
    if (!el || !isElementVisible(el)) return false;
    if (editingSliderEl && editingSliderEl !== el) {
      exitSliderEdit();
    }
    clearVisualFocus();
    currentEl = el;
    el.classList.add("tv-remote-focused");
    const parentCard = getCardContainer(el);
    if (parentCard) {
      parentCard.classList.add("tv-card-focused");
    }
    if (editingSliderEl === el) {
      el.classList.add("tv-slider-editing");
    }
    const tag = (el.tagName || "").toLowerCase();
    const isTextField =
      tag === "textarea" ||
      (tag === "input" && !["range", "checkbox", "radio", "button", "submit"].includes((el.type || "text").toLowerCase()));
    if (!isTextField && tag !== "select") {
      try {
        el.focus({ preventScroll: true });
      } catch (_e) {
        // Ignorer fokusfeil på eldre elementer
      }
    } else if (document.activeElement && document.activeElement !== document.body && !vkbdOverlayEl?.contains(document.activeElement)) {
      try {
        document.activeElement.blur();
      } catch (_e) {
        // Ignorer
      }
    }
    if (options.scroll !== false) {
      scrollFocusedIntoComfortableView(el);
    }
    if (options.autoTab === true) {
      maybeAutoPreviewTab(el);
    }
    return true;
  }

  function ensureValidFocus() {
    const layer = getActiveFocusRoot();
    if (layer.id !== lastActiveLayerId) {
      if (lastActiveLayerId === "root" && layer.id !== "root" && currentEl) {
        returnFocusStack.push(currentEl);
      }
      lastActiveLayerId = layer.id;
      const layerCandidates = getFocusableCandidates(layer.root);
      if (layerCandidates.length > 0) {
        const preferred =
          layer.root.querySelector("[data-tv-autofocus]") ||
          layerCandidates.find((c) => c.tagName === "INPUT" || c.tagName === "BUTTON") ||
          layerCandidates[0];
        setFocusElement(preferred);
        return currentEl;
      }
    }

    if (currentEl && isElementVisible(currentEl) && layer.root.contains(currentEl)) {
      if (!currentEl.classList.contains("tv-remote-focused")) {
        currentEl.classList.add("tv-remote-focused");
      }
      return currentEl;
    }

    while (returnFocusStack.length > 0) {
      const prev = returnFocusStack.pop();
      if (prev && isElementVisible(prev) && layer.root.contains(prev)) {
        setFocusElement(prev);
        return currentEl;
      }
    }

    const candidates = getFocusableCandidates(layer.root);
    if (candidates.length > 0) {
      const activeTab = layer.root.querySelector(".main-view-tab.is-active, [aria-selected='true']");
      setFocusElement(activeTab && isElementVisible(activeTab) ? activeTab : candidates[0]);
      return currentEl;
    }
    return null;
  }

  function scoreSpatialCandidates(fromEl, r0, pool, dir, mode) {
    // mode: "beam" (eksakt rad/stråle), "cone" (±45° nabospalte), eller "any" (fri sone-fallback)
    const cx0 = r0.left + r0.width / 2;
    const cy0 = r0.top + r0.height / 2;

    let bestEl = null;
    let bestScore = Infinity;

    for (let i = 0; i < pool.length; i += 1) {
      const cand = pool[i];
      if (cand === fromEl) continue;
      if (fromEl.contains(cand) || cand.contains(fromEl)) continue;

      const r1 = getNavigationRect(cand);
      const cx1 = r1.left + r1.width / 2;
      const cy1 = r1.top + r1.height / 2;
      const dx = cx1 - cx0;
      const dy = cy1 - cy0;

      if (dir === "right" || dir === "left") {
        if (dir === "right" && cx1 <= cx0 + 5) continue;
        if (dir === "left" && cx1 >= cx0 - 5) continue;

        const vOverlap = Math.max(0, Math.min(r0.bottom, r1.bottom) - Math.max(r0.top, r1.top));
        const minH = Math.max(12, Math.min(r0.height, r1.height));
        const sameRow = vOverlap >= minH * 0.22 || Math.abs(r1.top - r0.top) <= 58 || Math.abs(dy) <= 56;
        if (mode === "beam" && !sameRow) continue;
        if (mode === "cone") {
          // Tillat naturlig sprang over til nabospalte (f.eks. Favoritter -> Podkaster på Hjem-siden), men aldri tvers over hele siden
          if (Math.abs(dy) > Math.abs(dx) * 1.08 || Math.abs(dy) > 250) continue;
        }

        const primary =
          dir === "right"
            ? Math.max(1, r1.left >= r0.right ? r1.left - r0.right : Math.abs(dx))
            : Math.max(1, r1.right <= r0.left ? r0.left - r1.right : Math.abs(dx));
        const score = primary + Math.abs(dy) * (sameRow ? 0.6 : 2.2);
        if (score < bestScore) {
          bestScore = score;
          bestEl = cand;
        }
      } else if (dir === "down" || dir === "up") {
        if (dir === "down" && cy1 <= cy0 + 6) continue;
        if (dir === "up" && cy1 >= cy0 - 6) continue;

        const vOverlap = Math.max(0, Math.min(r0.bottom, r1.bottom) - Math.max(r0.top, r1.top));
        const minH = Math.max(12, Math.min(r0.height, r1.height));
        if (vOverlap > minH * 0.58) continue;

        const hOverlap = Math.max(0, Math.min(r0.right, r1.right) - Math.max(r0.left, r1.left));
        const minW = Math.max(12, Math.min(r0.width, r1.width));
        const sameCol = hOverlap >= minW * 0.20 || Math.abs(dx) <= 54;
        if (mode === "beam" && !sameCol) continue;

        const primary =
          dir === "down"
            ? Math.max(1, r1.top >= r0.bottom ? r1.top - r0.bottom : Math.abs(dy))
            : Math.max(1, r1.bottom <= r0.top ? r0.top - r1.bottom : Math.abs(dy));
        const score = primary * 1.35 + Math.abs(dx) * (sameCol ? 0.42 : 1.75) + (sameCol ? -40 : 0);
        if (score < bestScore) {
          bestScore = score;
          bestEl = cand;
        }
      }
    }
    return bestEl;
  }

  function findNextSpatialTarget(fromEl, dir) {
    const layer = getActiveFocusRoot();
    const candidates = getFocusableCandidates(layer.root);
    if (candidates.length === 0) return null;
    if (!fromEl || !isElementVisible(fromEl) || !layer.root.contains(fromEl)) {
      return candidates[0];
    }

    const r0 = getNavigationRect(fromEl);

    // Sone-separasjon på rot-nivå: Topplinjen (#midio-top-header-pill) vs. Hovedinnholdet (<main>)
    if (layer.id === "root") {
      const topHeader = document.getElementById("midio-top-header-pill");
      const mainContent = document.querySelector("main");
      if (topHeader && mainContent) {
        const inHeader = topHeader.contains(fromEl);
        const inMain = mainContent.contains(fromEl);

        if (inHeader) {
          const headerCands = candidates.filter((c) => topHeader.contains(c));
          if (dir === "left" || dir === "right") {
            return (
              scoreSpatialCandidates(fromEl, fromEl.getBoundingClientRect(), headerCands, dir, "beam") ||
              scoreSpatialCandidates(fromEl, fromEl.getBoundingClientRect(), headerCands, dir, "any")
            );
          }
          if (dir === "down") {
            const mainCands = candidates.filter((c) => mainContent.contains(c));
            // Foretrekk første hovedkort/knapp i den aktive visningen fremfor små høyrejusterte «Alle ->»-lenker
            const primaryMain = mainCands.filter((c) => !c.classList.contains("midio-text-link"));
            const pool = primaryMain.length > 0 ? primaryMain : mainCands;
            return pool[0] || null;
          }
          return scoreSpatialCandidates(fromEl, fromEl.getBoundingClientRect(), headerCands, "up", "any");
        }

        if (inMain) {
          const mainCands = candidates.filter((c) => mainContent.contains(c));
          if (dir === "left" || dir === "right") {
            // Trinn 1: Samme rad. Trinn 2: Naturlig ±45° kjegle til nabospalte (aldri låst fast mellom to spalter!)
            return (
              scoreSpatialCandidates(fromEl, r0, mainCands, dir, "beam") ||
              scoreSpatialCandidates(fromEl, r0, mainCands, dir, "cone")
            );
          }
          if (dir === "down") {
            return (
              scoreSpatialCandidates(fromEl, r0, mainCands, "down", "beam") ||
              scoreSpatialCandidates(fromEl, r0, mainCands, "down", "any")
            );
          }
          if (dir === "up") {
            const upInMain =
              scoreSpatialCandidates(fromEl, r0, mainCands, "up", "beam") ||
              scoreSpatialCandidates(fromEl, r0, mainCands, "up", "any");
            if (upInMain) return upInMain;
            // Øverst i hovedinnholdet -> løft fokus rett opp til aktiv fane i topplinjen!
            window.scrollTo(0, 0);
            const activeTab =
              topHeader.querySelector(".main-view-tab.is-active") ||
              topHeader.querySelector(".main-view-tab");
            if (activeTab && isElementVisible(activeTab)) return activeTab;
            const headerCands = candidates.filter((c) => topHeader.contains(c));
            return headerCands[0] || null;
          }
        }
      }
    }

    // Inne i modaler, skuffer og skjermtastatur:
    if (dir === "left" || dir === "right") {
      return (
        scoreSpatialCandidates(fromEl, r0, candidates, dir, "beam") ||
        scoreSpatialCandidates(fromEl, r0, candidates, dir, "cone") ||
        scoreSpatialCandidates(fromEl, r0, candidates, dir, "any")
      );
    }
    return (
      scoreSpatialCandidates(fromEl, r0, candidates, dir, "beam") ||
      scoreSpatialCandidates(fromEl, r0, candidates, dir, "any")
    );
  }

  function stepSliderValue(sliderEl, dir) {
    const min = parseFloat(sliderEl.min || "0");
    const max = parseFloat(sliderEl.max || "100");
    const cur = parseFloat(sliderEl.value || "0");
    const rawStep = sliderEl.step && sliderEl.step !== "any" ? parseFloat(sliderEl.step) : 0;
    const span = Math.max(1, max - min);
    const step = rawStep > 0 ? Math.max(rawStep, span >= 50 ? rawStep : rawStep) : span / 25;
    const sign = dir === "right" || dir === "up" ? 1 : -1;
    const next = Math.min(max, Math.max(min, cur + sign * step));
    const rounded = rawStep >= 1 ? Math.round(next) : Math.round(next * 100) / 100;
    sliderEl.value = String(rounded);
    sliderEl.dispatchEvent(new Event("input", { bubbles: true }));
    sliderEl.dispatchEvent(new Event("change", { bubbles: true }));
    updateSliderBadge();
  }

  // --- Fjernkontrollvennlig <select>-velger på TV ---
  function closeSelectOverlay() {
    if (selectOverlayEl) {
      selectOverlayEl.classList.add("hidden");
      selectOverlayEl.classList.remove("flex");
    }
    setTimeout(ensureValidFocus, 20);
  }

  function openSelectOverlay(selectEl) {
    if (!selectEl) return;
    if (!selectOverlayEl) {
      selectOverlayEl = document.createElement("div");
      selectOverlayEl.id = "tv-select-overlay";
      selectOverlayEl.setAttribute("role", "dialog");
      selectOverlayEl.setAttribute("aria-modal", "true");
      selectOverlayEl.className =
        "fixed inset-0 z-[115] hidden items-center justify-center bg-black/80 p-4 backdrop-blur-md";
      document.body.appendChild(selectOverlayEl);
    }
    while (selectOverlayEl.firstChild) {
      selectOverlayEl.removeChild(selectOverlayEl.firstChild);
    }

    const card = document.createElement("div");
    card.className =
      "glass-panel midio-scroll flex max-h-[82dvh] w-full max-w-md flex-col overflow-y-auto rounded-3xl border border-amber-400/35 p-5 shadow-2xl";

    const header = document.createElement("div");
    header.className = "flex items-center justify-between gap-3 border-b border-white/10 pb-3";
    const title = document.createElement("h3");
    title.className = "text-sm font-extrabold text-amber-300";
    title.textContent =
      selectEl.getAttribute("aria-label") ||
      (selectEl.id && document.querySelector("label[for='" + selectEl.id + "']")?.textContent?.trim()) ||
      tx("Velg alternativ", "Choose option");
    const closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "rounded-xl bg-white/10 px-3 py-1.5 text-xs font-bold text-zinc-200 hover:bg-white/20";
    closeBtn.textContent = tx("Lukk", "Close");
    closeBtn.addEventListener("click", closeSelectOverlay);
    header.appendChild(title);
    header.appendChild(closeBtn);
    card.appendChild(header);

    const list = document.createElement("div");
    list.className = "mt-3 space-y-1.5";
    let activeOptBtn = null;

    Array.from(selectEl.options || []).forEach((opt) => {
      if (opt.disabled) return;
      const btn = document.createElement("button");
      btn.type = "button";
      const isSel = opt.value === selectEl.value;
      btn.className = isSel
        ? "flex w-full items-center justify-between rounded-2xl border border-amber-400/60 bg-amber-500/20 px-4 py-2.5 text-left text-xs font-extrabold text-amber-200"
        : "flex w-full items-center justify-between rounded-2xl border border-white/10 bg-white/[0.04] px-4 py-2.5 text-left text-xs font-bold text-zinc-100 hover:bg-white/10";
      const lbl = document.createElement("span");
      lbl.textContent = opt.textContent || opt.value;
      btn.appendChild(lbl);
      if (isSel) {
        const mark = document.createElement("span");
        mark.textContent = "✓";
        btn.appendChild(mark);
        btn.setAttribute("data-tv-autofocus", "1");
        activeOptBtn = btn;
      }
      btn.addEventListener("click", () => {
        selectEl.value = opt.value;
        selectEl.dispatchEvent(new Event("input", { bubbles: true }));
        selectEl.dispatchEvent(new Event("change", { bubbles: true }));
        closeSelectOverlay();
      });
      list.appendChild(btn);
    });

    card.appendChild(list);
    selectOverlayEl.appendChild(card);
    selectOverlayEl.classList.remove("hidden");
    selectOverlayEl.classList.add("flex");
    returnFocusStack.push(selectEl);
    lastActiveLayerId = "tv-select-overlay";
    setFocusElement(activeOptBtn || list.querySelector("button") || closeBtn);
  }

  // --- Innebygd Norsk TV-Skjermtastatur (A–Å & PIN-talltastatur) ---
  function syncVkbdPreview() {
    if (!vkbdOverlayEl || !vkbdTargetInput) return;
    const prev = vkbdOverlayEl.querySelector("#tv-vkbd-preview");
    if (!prev) return;
    const val = vkbdTargetInput.value || "";
    const isPw = (vkbdTargetInput.type || "").toLowerCase() === "password";
    if (!val) {
      prev.textContent = vkbdTargetInput.getAttribute("placeholder") || tx("Skriv med piltaster + OK...", "Type with arrows + OK...");
      prev.classList.add("text-zinc-500");
      prev.classList.remove("text-white");
    } else {
      prev.textContent = isPw ? "•".repeat(val.length) : val;
      prev.classList.remove("text-zinc-500");
      prev.classList.add("text-white");
    }
  }

  function mutateVkbdInput(nextVal) {
    if (!vkbdTargetInput) return;
    const maxLen = vkbdTargetInput.maxLength > 0 ? vkbdTargetInput.maxLength : 500;
    vkbdTargetInput.value = String(nextVal).slice(0, maxLen);
    vkbdTargetInput.dispatchEvent(new Event("input", { bubbles: true }));
    syncVkbdPreview();
  }

  function closeVirtualKeyboard(commitAction) {
    const target = vkbdTargetInput;
    vkbdTargetInput = null;
    if (vkbdOverlayEl) {
      vkbdOverlayEl.classList.add("hidden");
      vkbdOverlayEl.classList.remove("flex");
    }
    if (target) {
      target.dispatchEvent(new Event("change", { bubbles: true }));
      if (commitAction) {
        target.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", code: "Enter", bubbles: true }));
        const form = target.closest("form");
        if (form) {
          if (typeof form.requestSubmit === "function") {
            form.requestSubmit();
          } else {
            form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
          }
        }
      }
    }
    setTimeout(ensureValidFocus, 35);
  }

  function renderVirtualKeyboardKeys() {
    if (!vkbdOverlayEl || !vkbdTargetInput) return;
    const gridWrap = vkbdOverlayEl.querySelector("#tv-vkbd-keys");
    if (!gridWrap) return;
    while (gridWrap.firstChild) {
      gridWrap.removeChild(gridWrap.firstChild);
    }

    const createKeyBtn = (label, actionFn, extraCls, autofocus) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className =
        "rounded-xl border border-white/12 bg-white/[0.07] px-2.5 py-2.5 text-center text-sm font-extrabold text-white transition hover:bg-white/15 " +
        (extraCls || "");
      btn.textContent = label;
      if (autofocus) btn.setAttribute("data-tv-autofocus", "1");
      btn.addEventListener("click", actionFn);
      return btn;
    };

    if (vkbdNumericOnly) {
      const numGrid = document.createElement("div");
      numGrid.className = "mx-auto grid max-w-xs grid-cols-3 gap-2";
      ["1", "2", "3", "4", "5", "6", "7", "8", "9"].forEach((d, idx) => {
        numGrid.appendChild(
          createKeyBtn(
            d,
            () => mutateVkbdInput((vkbdTargetInput.value || "") + d),
            "py-3 text-base",
            idx === 0
          )
        );
      });
      numGrid.appendChild(
        createKeyBtn(
          "ABC",
          () => {
            vkbdNumericOnly = false;
            renderVirtualKeyboardKeys();
          },
          "text-xs text-amber-200"
        )
      );
      numGrid.appendChild(
        createKeyBtn("0", () => mutateVkbdInput((vkbdTargetInput.value || "") + "0"), "py-3 text-base")
      );
      numGrid.appendChild(
        createKeyBtn(
          "⌫",
          () => mutateVkbdInput((vkbdTargetInput.value || "").slice(0, -1)),
          "text-rose-200"
        )
      );
      gridWrap.appendChild(numGrid);

      const actRow = document.createElement("div");
      actRow.className = "mx-auto mt-2.5 grid max-w-xs grid-cols-2 gap-2";
      actRow.appendChild(
        createKeyBtn(
          tx("Tøm", "Clear"),
          () => mutateVkbdInput(""),
          "border-white/10 text-xs text-zinc-300"
        )
      );
      actRow.appendChild(
        createKeyBtn(
          tx("✓ Ferdig / OK", "✓ Done / OK"),
          () => closeVirtualKeyboard(true),
          "border-amber-400/60 bg-amber-500 text-zinc-950 hover:bg-amber-400"
        )
      );
      gridWrap.appendChild(actRow);
    } else {
      const rows = [
        ["1", "2", "3", "4", "5", "6", "7", "8", "9", "0", "-"],
        ["q", "w", "e", "r", "t", "y", "u", "i", "o", "p", "å"],
        ["a", "s", "d", "f", "g", "h", "j", "k", "l", "ø", "æ"],
        ["z", "x", "c", "v", "b", "n", "m", ".", "@", "/", "_"],
      ];

      rows.forEach((row, rIdx) => {
        const rowEl = document.createElement("div");
        rowEl.className = "grid grid-cols-11 gap-1.5";
        row.forEach((ch, cIdx) => {
          const disp = vkbdUppercase ? ch.toUpperCase() : ch;
          rowEl.appendChild(
            createKeyBtn(
              disp,
              () => mutateVkbdInput((vkbdTargetInput.value || "") + disp),
              "",
              rIdx === 1 && cIdx === 0
            )
          );
        });
        gridWrap.appendChild(rowEl);
      });

      const bottomRow = document.createElement("div");
      bottomRow.className = "mt-1.5 grid grid-cols-12 gap-1.5";
      bottomRow.appendChild(
        createKeyBtn(
          vkbdUppercase ? "⇧ A→a" : "⇧ a→A",
          () => {
            vkbdUppercase = !vkbdUppercase;
            renderVirtualKeyboardKeys();
          },
          "col-span-2 text-xs text-amber-200"
        )
      );
      bottomRow.appendChild(
        createKeyBtn(
          tx("␣ Mellomrom", "␣ Space"),
          () => mutateVkbdInput((vkbdTargetInput.value || "") + " "),
          "col-span-4 text-xs"
        )
      );
      bottomRow.appendChild(
        createKeyBtn(
          tx("⌫ Slett", "⌫ Back"),
          () => mutateVkbdInput((vkbdTargetInput.value || "").slice(0, -1)),
          "col-span-2 text-xs text-rose-200"
        )
      );
      bottomRow.appendChild(
        createKeyBtn(
          tx("✕ Tøm", "✕ Clear"),
          () => mutateVkbdInput(""),
          "col-span-2 text-xs text-zinc-300"
        )
      );
      bottomRow.appendChild(
        createKeyBtn(
          tx("✓ Ferdig", "✓ Done"),
          () => closeVirtualKeyboard(true),
          "col-span-2 border-amber-400/60 bg-amber-500 text-xs text-zinc-950 hover:bg-amber-400"
        )
      );
      gridWrap.appendChild(bottomRow);
    }

    const firstKey = gridWrap.querySelector("[data-tv-autofocus]") || gridWrap.querySelector("button");
    if (firstKey) setFocusElement(firstKey, { scroll: false });
  }

  function openVirtualKeyboard(inputEl) {
    if (!inputEl) return;
    vkbdTargetInput = inputEl;
    const type = (inputEl.type || "text").toLowerCase();
    const idLower = (inputEl.id || "").toLowerCase();
    vkbdNumericOnly =
      type === "number" ||
      inputEl.getAttribute("inputmode") === "numeric" ||
      idLower.includes("pin");
    vkbdUppercase = false;

    if (!vkbdOverlayEl) {
      vkbdOverlayEl = document.createElement("div");
      vkbdOverlayEl.id = "tv-vkbd-overlay";
      vkbdOverlayEl.setAttribute("role", "dialog");
      vkbdOverlayEl.setAttribute("aria-modal", "true");
      vkbdOverlayEl.className =
        "fixed inset-x-0 bottom-0 z-[118] hidden items-end justify-center bg-black/75 p-3 backdrop-blur-md sm:p-5";
      document.body.appendChild(vkbdOverlayEl);
    }
    while (vkbdOverlayEl.firstChild) {
      vkbdOverlayEl.removeChild(vkbdOverlayEl.firstChild);
    }

    const panel = document.createElement("div");
    panel.className =
      "glass-panel w-full max-w-3xl rounded-3xl border border-amber-400/40 bg-zinc-950/95 p-4 shadow-2xl sm:p-5";

    const topRow = document.createElement("div");
    topRow.className = "flex items-center justify-between gap-3";
    const lbl = document.createElement("span");
    lbl.className = "text-xs font-extrabold uppercase tracking-wider text-amber-300";
    lbl.textContent =
      (inputEl.id && document.querySelector("label[for='" + inputEl.id + "']")?.textContent?.trim()) ||
      inputEl.getAttribute("aria-label") ||
      inputEl.getAttribute("placeholder") ||
      tx("Skjermtastatur", "On-Screen Keyboard");

    const closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "rounded-xl bg-white/10 px-3 py-1.5 text-xs font-bold text-zinc-200 hover:bg-white/20";
    closeBtn.textContent = tx("Lukk (Tilbake)", "Close (Back)");
    closeBtn.addEventListener("click", () => closeVirtualKeyboard(false));
    topRow.appendChild(lbl);
    topRow.appendChild(closeBtn);
    panel.appendChild(topRow);

    const preview = document.createElement("div");
    preview.id = "tv-vkbd-preview";
    preview.className =
      "mt-2.5 min-h-[2.6rem] truncate rounded-2xl border border-white/15 bg-black/70 px-4 py-2.5 font-mono text-base font-bold text-white";
    panel.appendChild(preview);

    const keysBox = document.createElement("div");
    keysBox.id = "tv-vkbd-keys";
    keysBox.className = "mt-3 space-y-1.5";
    panel.appendChild(keysBox);

    vkbdOverlayEl.appendChild(panel);
    vkbdOverlayEl.classList.remove("hidden");
    vkbdOverlayEl.classList.add("flex");

    returnFocusStack.push(inputEl);
    lastActiveLayerId = "tv-vkbd-overlay";
    syncVkbdPreview();
    renderVirtualKeyboardKeys();
  }

  // --- Aktivering (OK) og Tilbake (Back) ---
  function activateFocusedElement() {
    const el = ensureValidFocus();
    if (!el) return;
    const tag = (el.tagName || "").toLowerCase();
    const type = (el.type || "").toLowerCase();

    if (tag === "input" && type === "range") {
      if (editingSliderEl === el) {
        exitSliderEdit();
      } else {
        editingSliderEl = el;
        el.classList.add("tv-slider-editing");
        updateSliderBadge();
      }
      return;
    }

    if (tag === "select") {
      openSelectOverlay(el);
      return;
    }

    if (tag === "textarea" || (tag === "input" && !["checkbox", "radio", "button", "submit"].includes(type))) {
      openVirtualKeyboard(el);
      return;
    }

    el.click();
    setTimeout(ensureValidFocus, 60);
  }

  function handleBackAction() {
    if (editingSliderEl) {
      exitSliderEdit();
      return;
    }
    if (vkbdOverlayEl && !vkbdOverlayEl.classList.contains("hidden")) {
      closeVirtualKeyboard(false);
      return;
    }
    if (selectOverlayEl && !selectOverlayEl.classList.contains("hidden")) {
      closeSelectOverlay();
      return;
    }

    const layer = getActiveFocusRoot();
    if (layer.id !== "root") {
      const closeBtn =
        layer.root.querySelector("[data-close-modal], [data-close-popover]") ||
        layer.root.querySelector(
          "#close-fullscreen-player-btn, #help-close-btn, #close-theme-modal-btn, #close-customize-home-btn, #ab-modal-close-btn, #movie-modal-close-btn"
        ) ||
        Array.from(layer.root.querySelectorAll("button")).find((b) => {
          const txt = (b.textContent || "").trim();
          return txt === "×" || txt === "Lukk" || txt === "Close" || txt === "Avbryt" || txt === "Cancel";
        });
      if (closeBtn) {
        closeBtn.click();
        setTimeout(ensureValidFocus, 60);
        return;
      }
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", code: "Escape", bubbles: true }));
      setTimeout(ensureValidFocus, 60);
      return;
    }

    // På rot-nivå: hopp raskt opp til aktiv hovedfane i navigasjonen
    const activeTab =
      document.querySelector(".main-view-tab.is-active") ||
      document.querySelector("[data-main-view='listen']") ||
      document.getElementById("open-fullscreen-player-btn");
    if (activeTab && isElementVisible(activeTab)) {
      setFocusElement(activeTab);
      window.scrollTo(0, 0);
    }
  }

  // --- Hurtigtaster (Fargetaster, Medietaster & Talltaster) ---
  function triggerColorShortcut(colorKey) {
    exitSliderEdit();
    if (vkbdOverlayEl && !vkbdOverlayEl.classList.contains("hidden")) {
      closeVirtualKeyboard(false);
    }
    if (colorKey === "f_red") {
      const fsModal = document.getElementById("fullscreen-player-modal");
      if (fsModal && isElementVisible(fsModal)) {
        document.getElementById("close-fullscreen-player-btn")?.click();
      } else {
        document.getElementById("open-fullscreen-player-btn")?.click();
      }
    } else if (colorKey === "f_green") {
      document.getElementById("toggle-speakers-popover-btn")?.click();
    } else if (colorKey === "f_yellow") {
      document.getElementById("toggle-sound-popover-btn")?.click();
    } else if (colorKey === "f_blue") {
      const gsModal = document.getElementById("global-search-modal");
      if (gsModal && isElementVisible(gsModal)) {
        const gsInp = gsModal.querySelector("input[type='search'], input[type='text']");
        if (gsInp) openVirtualKeyboard(gsInp);
      } else {
        (document.getElementById("open-global-search-btn") || document.getElementById("quick-open-search-btn"))?.click();
        setTimeout(() => {
          const gsInp = document.querySelector("#global-search-modal input[type='search'], #global-search-modal input[type='text']");
          if (gsInp && isElementVisible(gsInp)) {
            openVirtualKeyboard(gsInp);
          }
        }, 90);
      }
    }
    setTimeout(ensureValidFocus, 80);
  }

  function handleNumberShortcut(digit) {
    if (vkbdOverlayEl && !vkbdOverlayEl.classList.contains("hidden") && vkbdTargetInput) {
      mutateVkbdInput((vkbdTargetInput.value || "") + digit);
      return;
    }
    // Dersom vi står på PIN-låsesiden (locked.html) eller login-modal er åpen, legg siffer rett inn i PIN-feltet!
    const pinInput = [
      document.getElementById("access-unlock-pin"),
      document.getElementById("login-pin"),
    ].find((inp) => inp && isElementVisible(inp));
    if (pinInput) {
      pinInput.value = (pinInput.value || "") + digit;
      pinInput.dispatchEvent(new Event("input", { bubbles: true }));
      setFocusElement(pinInput);
      return;
    }
    // Ellers: hurtigvalg av 1.–9. favorittkort på forsiden dersom synlig
    const idx = parseInt(digit, 10) - 1;
    if (idx >= 0) {
      const favCards = Array.from(
        document.querySelectorAll("[data-station-slug], .favorite-station-card button, #favorites-grid button")
      ).filter(isElementVisible);
      if (idx < favCards.length) {
        setFocusElement(favCards[idx]);
        favCards[idx].click();
      }
    }
  }

  function dispatchRemoteCommand(cmd, source) {
    if (!enabled) return;
    const now = performance.now();
    // 1-til-1 tvilling-absorbering (opptil 720 ms): når Wayland kjerne-evdev ("dom") og hostd SSE ("cec")
    // leverer samme fysiske fjernkontrolltrykk, absorberes tvillingen selv om lazy-lasting av filmplakater
    // forsinker SSE-hendelsen forbi 200 ms – mens raske ekte dobbeltklikk fra samme kilde går rett igjennom!
    if (source === "dom" || source === "cec") {
      const pend = crossTwinPending.get(cmd);
      if (pend && now - pend.ts < 720) {
        if (pend.source !== source && pend.count > 0) {
          pend.count -= 1;
          if (pend.count <= 0) {
            crossTwinPending.delete(cmd);
          }
          return;
        }
        pend.count = Math.min(6, pend.count + 1);
        pend.ts = now;
      } else {
        crossTwinPending.set(cmd, { source, count: 1, ts: now });
      }
    }

    if (cmd === "up" || cmd === "down" || cmd === "left" || cmd === "right") {
      if (editingSliderEl && isElementVisible(editingSliderEl)) {
        stepSliderValue(editingSliderEl, cmd);
        return;
      }
      const cur = ensureValidFocus();
      const next = findNextSpatialTarget(cur, cmd);
      if (next) {
        setFocusElement(next, { autoTab: cmd === "left" || cmd === "right" });
      }
      return;
    }

    if (cmd === "select") {
      activateFocusedElement();
      return;
    }

    if (cmd === "back") {
      handleBackAction();
      return;
    }

    if (cmd === "f_red" || cmd === "f_green" || cmd === "f_yellow" || cmd === "f_blue") {
      triggerColorShortcut(cmd);
      return;
    }

    if (cmd === "play_pause" || cmd === "play" || cmd === "pause" || cmd === "stop") {
      const moviePause = document.getElementById("movies-tv-pause-btn");
      const movieStop = document.getElementById("movies-tv-stop-btn");
      if (cmd === "stop" && movieStop && isElementVisible(movieStop)) {
        movieStop.click();
        return;
      }
      if (moviePause && isElementVisible(moviePause)) {
        moviePause.click();
        return;
      }
      document.getElementById("btn-stop-playback")?.click();
      return;
    }

    if (cmd === "channel_up" || cmd === "next" || cmd === "forward") {
      const nextBtn = document.getElementById("pill-next-btn") || document.getElementById("btn-seek-fwd");
      if (nextBtn && isElementVisible(nextBtn)) {
        nextBtn.click();
      }
      return;
    }

    if (cmd === "channel_down" || cmd === "prev" || cmd === "rewind") {
      const prevBtn = document.getElementById("pill-prev-btn") || document.getElementById("btn-seek-back");
      if (prevBtn && isElementVisible(prevBtn)) {
        prevBtn.click();
      }
      return;
    }

    if (cmd.startsWith("num_") && cmd.length === 5) {
      handleNumberShortcut(cmd.slice(4));
    }
  }

  // --- Tastatur- og USB/BT-fjernkontroll-lytter ---
  function mapDomKeyToRemoteCmd(key, typingDirectly) {
    if (key === "ArrowUp") return "up";
    if (key === "ArrowDown") return "down";
    if (key === "ArrowLeft" && !typingDirectly) return "left";
    if (key === "ArrowRight" && !typingDirectly) return "right";
    if (key === "Enter" && !typingDirectly) return "select";
    if (key === "Escape" || key === "BrowserBack" || key === "GoBack" || (key === "Backspace" && !typingDirectly)) return "back";
    if (key === "MediaPlayPause") return "play_pause";
    if (key === "MediaStop") return "stop";
    if ((key === "MediaTrackNext" || key === "ChannelUp" || key === "PageUp") && !typingDirectly) return "channel_up";
    if ((key === "MediaTrackPrevious" || key === "ChannelDown" || key === "PageDown") && !typingDirectly) return "channel_down";
    if (key === "ColorF0Red" || key === "F1") return "f_red";
    if (key === "ColorF1Green" || key === "F2") return "f_green";
    if (key === "ColorF2Yellow" || key === "F3") return "f_yellow";
    if (key === "ColorF3Blue" || key === "F4") return "f_blue";
    if (/^[0-9]$/.test(key) && !typingDirectly) return "num_" + key;
    return "";
  }

  function onGlobalKeyUp(ev) {
    const cmd = mapDomKeyToRemoteCmd(ev.key, false);
    if (cmd) {
      domHeldSince.delete(cmd);
      domLastRepeatTs.delete(cmd);
    }
  }

  function onGlobalKeyDown(ev) {
    if (!enabled) return;
    if (ev.ctrlKey || ev.metaKey || ev.altKey) return;

    // Dersom bruker skriver med et fysisk USB/Bluetooth-tastatur direkte i et fokusert inputfelt utenfor skjermtastaturet
    const active = document.activeElement;
    const activeTag = (active?.tagName || "").toLowerCase();
    const typingDirectly =
      (activeTag === "input" || activeTag === "textarea") &&
      !["range", "checkbox", "radio", "button", "submit"].includes((active.type || "").toLowerCase());

    const cmd = mapDomKeyToRemoteCmd(ev.key, typingDirectly);
    if (!cmd) return;

    ev.preventDefault();
    const now = performance.now();
    const isNavRepeatAllowed = cmd === "up" || cmd === "down" || cmd === "left" || cmd === "right";
    if (ev.repeat) {
      // Ignorer falsk 500 ms Linux rc_core autorepeat som fyres før HDMI-CEC sin 550 ms slippgrense ved enkeltklikk
      if (!isNavRepeatAllowed) return;
      const heldStart = domHeldSince.get(cmd);
      if (heldStart === undefined || now - heldStart < 780) {
        return;
      }
      const prevRep = domLastRepeatTs.get(cmd) || 0;
      if (now - prevRep < 165) {
        return;
      }
      domLastRepeatTs.set(cmd, now);
    } else {
      domHeldSince.set(cmd, now);
      domLastRepeatTs.delete(cmd);
    }

    dispatchRemoteCommand(cmd, "dom");
  }

  // --- Vedvarende Sanntids SSE-strøm (/api/player/tv/remote-stream) med Long-Poll-fallback ---
  function startCecRealtimeStream() {
    if (typeof window.EventSource === "function") {
      if (remoteEventSource) return;
      try {
        const es = new window.EventSource("/api/player/tv/remote-stream");
        remoteEventSource = es;
        es.onmessage = (msg) => {
          if (!enabled || !msg || !msg.data) return;
          try {
            const payload = JSON.parse(msg.data);
            if (typeof payload.seq === "number" && payload.seq >= 0) {
              remoteSeq = payload.seq;
            }
            if (payload.type === "key" && payload.key) {
              dispatchRemoteCommand(String(payload.key), "cec");
            }
          } catch (_e) {
            // Ignorer korrupt frame
          }
        };
        return;
      } catch (_err) {
        remoteEventSource = null;
      }
    }
    startCecLongPollLoop();
  }
  async function startCecLongPollLoop() {
    if (pollRunning) return;
    pollRunning = true;

    while (enabled) {
      pollAbortCtrl = new AbortController();
      const waitMs = remoteSeq > 0 ? 10000 : 0;
      const url = "/api/player/tv/remote-events?since=" + encodeURIComponent(String(remoteSeq)) + "&wait_ms=" + waitMs;
      try {
        const resp = await fetch(url, {
          method: "GET",
          credentials: "same-origin",
          cache: "no-store",
          signal: pollAbortCtrl.signal,
        });
        if (!resp.ok) {
          await new Promise((r) => setTimeout(r, 2500));
          continue;
        }
        const data = await resp.json();
        if (data && data.ok) {
          const hadBaseline = remoteSeq > 0;
          if (typeof data.seq === "number" && data.seq >= 0) {
            remoteSeq = data.seq;
          }
          if (hadBaseline && Array.isArray(data.events)) {
            for (let i = 0; i < data.events.length; i += 1) {
              const ev = data.events[i];
              if (ev && ev.key) {
                dispatchRemoteCommand(String(ev.key), "cec");
              }
            }
          }
        }
      } catch (err) {
        if (!enabled) break;
        if (err && err.name === "AbortError") continue;
        await new Promise((r) => setTimeout(r, 2000));
      }
    }
    pollRunning = false;
  }

  async function switchBackToClassicHud() {
    try {
      await fetch("/api/player/tv/ui-mode", {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": getCsrfToken(),
        },
        body: JSON.stringify({ tv_ui_mode: "classic" }),
      });
    } catch (_e) {
      // midio-hostd stopper kiosk-tjenesten og viser klassisk hvileskjerm
    }
  }

  function ensureHintBar() {
    if (hintBarEl) {
      hintBarEl.classList.remove("hidden");
      return;
    }
    hintBarEl = document.createElement("div");
    hintBarEl.id = "tv-remote-hint-bar";
    hintBarEl.className =
      "fixed inset-x-0 bottom-0 z-[90] flex flex-wrap items-center justify-between gap-2 border-t border-white/15 bg-zinc-950 px-4 py-2 text-[11px] font-bold text-zinc-200 shadow-2xl";

    const left = document.createElement("div");
    left.className = "flex flex-wrap items-center gap-3";

    const makeLegend = (dotCls, badgeTxt, labelTxt, onClickFn) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.setAttribute("data-tv-ignore", "1");
      btn.className = "inline-flex items-center gap-1.5 rounded-lg px-1.5 py-0.5 transition hover:bg-white/10";
      if (dotCls) {
        const dot = document.createElement("span");
        dot.className = "inline-block h-2.5 w-2.5 rounded-full " + dotCls;
        btn.appendChild(dot);
      } else if (badgeTxt) {
        const b = document.createElement("span");
        b.className = "rounded border border-white/20 bg-white/10 px-1.5 py-0.2 font-mono text-[10px] font-extrabold text-amber-300";
        b.textContent = badgeTxt;
        btn.appendChild(b);
      }
      const txt = document.createElement("span");
      txt.textContent = labelTxt;
      btn.appendChild(txt);
      if (onClickFn) btn.addEventListener("click", onClickFn);
      return btn;
    };

    left.appendChild(makeLegend("", "✥ + OK", tx("Velg", "Select"), activateFocusedElement));
    left.appendChild(makeLegend("", "↩", tx("Tilbake", "Back"), handleBackAction));
    if (!document.getElementById("lock-app-root")) {
      left.appendChild(makeLegend("bg-rose-500", "", tx("Spiller nå", "Now Playing"), () => triggerColorShortcut("f_red")));
      left.appendChild(makeLegend("bg-emerald-500", "", tx("Høyttalere", "Speakers"), () => triggerColorShortcut("f_green")));
      left.appendChild(makeLegend("bg-amber-400", "", tx("Lyd & EQ", "Sound & EQ"), () => triggerColorShortcut("f_yellow")));
      left.appendChild(makeLegend("bg-sky-400", "", tx("Søk", "Search"), () => triggerColorShortcut("f_blue")));
    }
    hintBarEl.appendChild(left);

    const right = document.createElement("div");
    right.className = "flex items-center gap-2";
    if (isTvKiosk) {
      const zoomWrap = document.createElement("div");
      zoomWrap.className = "inline-flex items-center gap-1 rounded-xl border border-white/12 bg-white/[0.05] px-1.5 py-0.5";
      const zOutBtn = document.createElement("button");
      zOutBtn.type = "button";
      zOutBtn.className = "rounded-lg px-2 py-0.5 text-xs font-extrabold text-zinc-200 hover:bg-white/15";
      zOutBtn.textContent = "A−";
      zOutBtn.addEventListener("click", () => applyStoredTvZoom(-1));
      const zLbl = document.createElement("span");
      zLbl.id = "tv-kiosk-zoom-label";
      zLbl.className = "min-w-[2.8rem] text-center font-mono text-[10px] font-bold text-amber-300";
      zLbl.textContent = "118%";
      const zInBtn = document.createElement("button");
      zInBtn.type = "button";
      zInBtn.className = "rounded-lg px-2 py-0.5 text-xs font-extrabold text-zinc-200 hover:bg-white/15";
      zInBtn.textContent = "A+";
      zInBtn.addEventListener("click", () => applyStoredTvZoom(1));
      zoomWrap.appendChild(zOutBtn);
      zoomWrap.appendChild(zLbl);
      zoomWrap.appendChild(zInBtn);
      right.appendChild(zoomWrap);

      const classicBtn = document.createElement("button");
      classicBtn.type = "button";
      classicBtn.className =
        "rounded-xl border border-white/15 bg-white/[0.07] px-3 py-1 text-[11px] font-extrabold text-amber-200 transition hover:bg-white/15";
      classicBtn.textContent = tx("Bytt til klassisk TV-hvileskjerm", "Switch to Classic TV Standby");
      classicBtn.addEventListener("click", switchBackToClassicHud);
      right.appendChild(classicBtn);
    } else {
      const exitTestBtn = document.createElement("button");
      exitTestBtn.type = "button";
      exitTestBtn.className =
        "rounded-xl border border-white/15 bg-white/[0.07] px-2.5 py-1 text-[11px] font-bold text-zinc-300 transition hover:bg-white/15";
      exitTestBtn.textContent = tx("Avslutt fjernkontroll-modus", "Exit Remote Mode");
      exitTestBtn.addEventListener("click", () => disableRemoteMode());
      right.appendChild(exitTestBtn);
    }
    hintBarEl.appendChild(right);
    document.body.appendChild(hintBarEl);
  }

  function enableRemoteMode() {
    if (enabled) return;
    enabled = true;
    document.documentElement.classList.add("tv-remote-active");
    if (isTvKiosk) {
      document.documentElement.classList.add("tv-kiosk-mode");
      applyStoredTvZoom(0);
    }
    ensureHintBar();
    if (isTvKiosk) {
      applyStoredTvZoom(0);
    }
    window.addEventListener("keydown", onGlobalKeyDown, true);
    window.addEventListener("keyup", onGlobalKeyUp, true);
    setTimeout(() => {
      ensureValidFocus();
      startCecRealtimeStream();
    }, 40);
  }

  function disableRemoteMode() {
    if (!enabled) return;
    enabled = false;
    exitSliderEdit();
    closeVirtualKeyboard(false);
    closeSelectOverlay();
    clearVisualFocus();
    document.documentElement.classList.remove("tv-remote-active");
    if (!isTvKiosk) {
      document.documentElement.classList.remove("tv-kiosk-mode");
    }
    if (hintBarEl) hintBarEl.classList.add("hidden");
    window.removeEventListener("keydown", onGlobalKeyDown, true);
    window.removeEventListener("keyup", onGlobalKeyUp, true);
    domHeldSince.clear();
    domLastRepeatTs.clear();
    crossTwinPending.clear();
    if (remoteEventSource) {
      try {
        remoteEventSource.close();
      } catch (_e) {
        // Ignorer
      }
      remoteEventSource = null;
    }
    if (pollAbortCtrl) {
      try {
        pollAbortCtrl.abort();
      } catch (_e) {
        // Ignorer
      }
    }
  }

  // Eksponer API for UI-knapper og feilsøking
  window.MidioTvRemote = {
    isEnabled: () => enabled,
    isTvKiosk: () => isTvKiosk,
    enable: enableRemoteMode,
    disable: disableRemoteMode,
    toggle: () => (enabled ? disableRemoteMode() : enableRemoteMode()),
    dispatch: (cmd) => dispatchRemoteCommand(cmd, "api"),
  };

  if (wantInitialRemote) {
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", enableRemoteMode, { once: true });
    } else {
      enableRemoteMode();
    }
  }
})();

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
    "nas-folder-browser-modal",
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
    "movies-series-drawer",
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
  let currentFocusedCard = null;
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
  let activeRectCache = null;
  let activeCardCache = null;

  // Tilstandsløs motkilde-vakt (dersom både USB/DOM og CEC er aktive samtidig i testmiljø)
  let lastHandledKey = "";
  let lastHandledSource = "";
  let lastHandledTs = -9999;
  const domHeldSince = new Map(); // cmd -> performance.now() ved første fysiske keydown
  const domLastRepeatTs = new Map(); // cmd -> performance.now() ved forrige godkjente repeat

  let pollAbortCtrl = null;
  let pollRunning = false;
  let remoteEventSource = null;
  let sseReconnectTimer = null;
  let remoteSeq = 0;
  let lastFocusMemory = null; // { cx: number, cy: number, zone: "header" | "main" | "other" }

  const TV_ZOOM_STEPS = [88, 100, 114, 128];
  const TV_ZOOM_STORAGE_KEY = "midio_tv_kiosk_zoom_v2_pct";

  function applyStoredTvZoom(deltaStep) {
    if (!isTvKiosk) return 100;
    let cur = 100;
    try {
      const saved = parseInt(window.localStorage.getItem(TV_ZOOM_STORAGE_KEY) || "100", 10);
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
    const menuZoomLbl = document.getElementById("tv-kiosk-menu-zoom-label");
    if (menuZoomLbl) menuZoomLbl.textContent = cur + "%";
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
    if (el.classList && el.classList.contains("hidden")) return false;
    if (el.hidden || el.getAttribute("aria-hidden") === "true") return false;
    if (el.closest(".hidden, [hidden], [aria-hidden='true']")) return false;
    const closedDetails = el.closest("details:not([open])");
    if (closedDetails) {
      const sum = closedDetails.querySelector(":scope > summary");
      if (el !== sum && (!sum || !sum.contains(el))) return false;
    }
    if (el.offsetWidth < 6 || el.offsetHeight < 6) return false;
    return true;
  }

  function getActiveFocusRoot() {
    for (let i = 0; i < LAYER_PRIORITY_IDS.length; i += 1) {
      const id = LAYER_PRIORITY_IDS[i];
      const el = document.getElementById(id);
      if (el && !el.classList.contains("hidden") && isElementVisible(el)) {
        return { id, root: el };
      }
    }
    const genericDialogs = document.querySelectorAll("[role='dialog'][aria-modal='true']:not(.hidden)");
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
    if (activeCardCache && activeCardCache.has(el)) {
      return activeCardCache.get(el);
    }
    const card = el.closest(
      ".tv-media-card, .station-card, [data-book-uid], .spatial-showcase-card, .podcast-feed-card, .spatial-fav-item"
    );
    if (activeCardCache) activeCardCache.set(el, card);
    return card;
  }

  function getNavigationRect(el) {
    if (activeRectCache && activeRectCache.has(el)) {
      return activeRectCache.get(el);
    }
    let rect;
    const card = getCardContainer(el);
    if (card && !card.classList.contains("hidden")) {
      let multi = card.dataset.tvMultiBtn;
      if (!multi) {
        const innerBtns = card.querySelectorAll("button:not([disabled]):not([data-tv-secondary]):not([data-tv-ignore]):not(.tv-kiosk-hide)");
        let visCount = 0;
        for (let i = 0; i < innerBtns.length; i += 1) {
          if (isElementVisible(innerBtns[i])) visCount += 1;
          if (visCount > 1) break;
        }
        multi = visCount > 1 ? "2" : "1";
        card.dataset.tvMultiBtn = multi;
      }
      rect = multi === "2" ? el.getBoundingClientRect() : card.getBoundingClientRect();
    } else {
      rect = el.getBoundingClientRect();
    }
    if (activeRectCache) activeRectCache.set(el, rect);
    return rect;
  }

  function collectCandidatesFromScope(scope, list) {
    if (!scope || scope.classList?.contains("hidden")) return;
    const raw = scope.querySelectorAll(FOCUSABLE_SELECTOR);
    for (let i = 0; i < raw.length; i += 1) {
      const el = raw[i];
      if (el.hasAttribute("data-tv-ignore") || el.hasAttribute("data-tv-secondary")) continue;
      if (isTvKiosk && el.classList.contains("tv-kiosk-hide")) continue;
      if (el.closest(".hidden, [hidden], [aria-hidden='true']")) continue;
      const outerRoleBtn = el.parentElement?.closest("[role='button'][tabindex='0']");
      if (outerRoleBtn && outerRoleBtn !== el && scope.contains(outerRoleBtn) && !outerRoleBtn.classList.contains("hidden")) {
        continue;
      }
      if (!isElementVisible(el)) continue;
      list.push(el);
    }
  }

  function getFocusableCandidates(rootEl) {
    const scope = rootEl || document.body;
    const list = [];
    if (scope === document.body) {
      // Skann KUN aktiv topplinje, aktiv hovedseksjon og bunnlinje – hopper over tusenvis av skjulte noder i andre faner/modaler!
      collectCandidatesFromScope(document.getElementById("midio-top-header-pill"), list);
      const mainEl = document.querySelector("main");
      if (mainEl) {
        const activeViews = mainEl.querySelectorAll(":scope > div:not(.hidden), :scope > section:not(.hidden)");
        if (activeViews.length > 0) {
          for (let i = 0; i < activeViews.length; i += 1) {
            collectCandidatesFromScope(activeViews[i], list);
          }
        } else {
          collectCandidatesFromScope(mainEl, list);
        }
      } else {
        collectCandidatesFromScope(document.getElementById("lock-app-root") || document.body, list);
      }
      collectCandidatesFromScope(hintBarEl, list);
      return list;
    }
    collectCandidatesFromScope(scope, list);
    return list;
  }

  function clearVisualFocus() {
    if (currentEl) {
      currentEl.classList.remove("tv-remote-focused", "tv-slider-editing");
    }
    if (currentFocusedCard) {
      currentFocusedCard.classList.remove("tv-card-focused");
      currentFocusedCard = null;
    }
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
    const headerEl = document.getElementById("midio-top-header-pill");
    if ((headerEl && headerEl.contains(el)) || (hintBarEl && hintBarEl.contains(el))) {
      return;
    }

    const cardBox = getCardContainer(el);
    let targetBox = cardBox || el;
    let rect = targetBox.getBoundingClientRect();

    // Rull eventuelle indre rullbare containere både horisontalt (f.eks. podkast-striper) og vertikalt (modaler/lister)
    let handledVerticalInner = false;
    let scrollParent = targetBox.parentElement;
    while (scrollParent && scrollParent !== document.body && scrollParent !== document.documentElement) {
      const overflowXDelta = scrollParent.scrollWidth - scrollParent.clientWidth;
      const overflowYDelta = scrollParent.scrollHeight - scrollParent.clientHeight;
      if (overflowXDelta > 8 || overflowYDelta > 8) {
        const st = window.getComputedStyle(scrollParent);
        const canScrollX = overflowXDelta > 8 && (st.overflowX === "auto" || st.overflowX === "scroll");
        const canScrollY = overflowYDelta > 8 && (st.overflowY === "auto" || st.overflowY === "scroll");

        if (canScrollX) {
          const pRect = scrollParent.getBoundingClientRect();
          const padX = Math.min(64, pRect.width * 0.14);
          if (rect.left < pRect.left + padX) {
            scrollParent.scrollLeft += rect.left - (pRect.left + padX);
          } else if (rect.right > pRect.right - padX) {
            scrollParent.scrollLeft += rect.right - (pRect.right - padX);
          }
          rect = targetBox.getBoundingClientRect();
        }

        if (canScrollY && !handledVerticalInner) {
          const pRect = scrollParent.getBoundingClientRect();
          const pSafeTop = pRect.top + Math.min(56, pRect.height * 0.18);
          const pSafeBot = pRect.bottom - Math.min(56, pRect.height * 0.18);
          if (rect.top < pSafeTop) {
            scrollParent.scrollTop += rect.top - pSafeTop;
          } else if (rect.bottom > pSafeBot) {
            const want = rect.bottom - pSafeBot;
            const cap = Math.max(0, rect.top - pSafeTop);
            scrollParent.scrollTop += rect.height > pSafeBot - pSafeTop ? Math.min(want, cap) : want;
          }
          handledVerticalInner = true;
        }
      }
      scrollParent = scrollParent.parentElement;
    }

    if (handledVerticalInner) {
      return 0;
    }

    const vh = window.innerHeight;
    const headerBottom = headerEl ? Math.max(76, Math.round(headerEl.getBoundingClientRect().bottom)) : 78;
    const safeTop = headerBottom + 14;
    const safeBottom = vh - 54;
    const availH = Math.max(140, safeBottom - safeTop);

    // Dersom ytre kort/panel er høyere enn hele den synlige skjermflaten, mål selve den fokuserte knappen
    if (rect.height > availH && targetBox !== el) {
      targetBox = el;
      rect = el.getBoundingClientRect();
    }

    let dy = 0;
    if (rect.height <= availH * 0.56) {
      // Kompakte rader, knapper og kort: hold rolig innenfor komfortsonen uten brå rykk
      const comfortTop = Math.max(safeTop, Math.round(vh * 0.18));
      const comfortBottom = Math.min(safeBottom, Math.round(vh * 0.80));
      if (rect.top < comfortTop) {
        dy = rect.top - comfortTop;
      } else if (rect.bottom > comfortBottom) {
        dy = rect.bottom - comfortBottom;
      }
    } else if (rect.top < safeTop) {
      dy = rect.top - safeTop;
    } else if (rect.bottom > safeBottom) {
      const wantDown = rect.bottom - safeBottom;
      const maxDownWithoutClippingTop = Math.max(0, rect.top - safeTop);
      dy = rect.height <= availH ? Math.min(wantDown, maxDownWithoutClippingTop) : wantDown;
    }

    if (Math.abs(dy) >= 1) {
      window.scrollBy(0, dy);
      return dy;
    }
    return 0;
  }

  function rememberFocusPosition(el, preRect, scrollDy) {
    if (!el) return;
    const topHeader = document.getElementById("midio-top-header-pill");
    const mainContent = document.querySelector("main");
    let zone = "other";
    if (topHeader && topHeader.contains(el)) {
      zone = "header";
    } else if (mainContent && mainContent.contains(el)) {
      zone = "main";
    }
    const r = preRect || getNavigationRect(el);
    const dy = typeof scrollDy === "number" ? scrollDy : 0;
    lastFocusMemory = {
      cx: r.left + r.width / 2,
      cy: r.top - dy + r.height / 2,
      zone,
    };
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
    if (parentCard && parentCard !== el) {
      parentCard.classList.add("tv-card-focused");
      currentFocusedCard = parentCard;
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
    const preRect = el.getBoundingClientRect();
    let scrollDy = 0;
    if (options.scroll !== false) {
      scrollDy = scrollFocusedIntoComfortableView(el) || 0;
    }
    rememberFocusPosition(el, preRect, scrollDy);
    return true;
  }

  function findNearestCandidateToPoint(pool, cx, cy) {
    let best = null;
    let bestDist = Infinity;
    for (let i = 0; i < pool.length; i += 1) {
      const c = pool[i];
      const r = getNavigationRect(c);
      const dx = r.left + r.width / 2 - cx;
      const dy = r.top + r.height / 2 - cy;
      const dist = Math.hypot(dx, dy);
      if (dist < bestDist) {
        bestDist = dist;
        best = c;
      }
    }
    return best;
  }

  function getLayerPriorityDepth(layerId) {
    if (layerId === "root") return 999;
    const idx = LAYER_PRIORITY_IDS.indexOf(layerId);
    return idx >= 0 ? idx : 500;
  }

  function ensureValidFocus() {
    const layer = getActiveFocusRoot();
    if (layer.id !== lastActiveLayerId) {
      const prevDepth = getLayerPriorityDepth(lastActiveLayerId);
      const nextDepth = getLayerPriorityDepth(layer.id);
      lastActiveLayerId = layer.id;

      // Åpner ny modal/skuff over nåværende visning: lagre kortet/knappen brukeren kom fra på fokusstakken
      if (nextDepth < prevDepth) {
        if (currentEl && returnFocusStack[returnFocusStack.length - 1] !== currentEl) {
          returnFocusStack.push(currentEl);
        }
        const layerCandidates = getFocusableCandidates(layer.root);
        if (layerCandidates.length > 0) {
          const preferred =
            layer.root.querySelector("[data-tv-autofocus]") ||
            layerCandidates.find((c) => c.tagName === "INPUT" || c.tagName === "BUTTON") ||
            layerCandidates[0];
          setFocusElement(preferred);
          return currentEl;
        }
      } else {
        // Lukker modal/skuff og går tilbake til hovedvisningen (eller underliggende modal):
        // gjenopprett fokus direkte på kortet brukeren valgte uten å scrolle tilbake til toppen!
        while (returnFocusStack.length > 0) {
          const topSaved = returnFocusStack[returnFocusStack.length - 1];
          if (!topSaved || !topSaved.isConnected || !isElementVisible(topSaved)) {
            returnFocusStack.pop();
            continue;
          }
          if (layer.root.contains(topSaved)) {
            returnFocusStack.pop();
            setFocusElement(topSaved, { scroll: false });
            return currentEl;
          }
          break;
        }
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
      // Dersom en liste/filterrad i <main> nettopp ble tegnet på nytt, behold fokus på nærmeste element i <main>
      // i stedet for å kaste brukeren helt opp til toppmenyen!
      if (layer.id === "root" && lastFocusMemory && lastFocusMemory.zone === "main") {
        const mainContent = document.querySelector("main");
        const mainPool = mainContent ? candidates.filter((c) => mainContent.contains(c)) : [];
        const nearestInMain = findNearestCandidateToPoint(mainPool, lastFocusMemory.cx, lastFocusMemory.cy);
        if (nearestInMain) {
          setFocusElement(nearestInMain, { scroll: false });
          return currentEl;
        }
      }
      const activeTab = layer.root.querySelector(".main-view-tab.is-active, [aria-selected='true']");
      setFocusElement(activeTab && isElementVisible(activeTab) ? activeTab : candidates[0]);
      return currentEl;
    }
    return null;
  }

  function pickFirstPrimaryMainTarget(mainContent, candidates) {
    const mainCands = candidates || getFocusableCandidates(mainContent);
    if (mainCands.length === 0) return null;
    const primary = mainCands.filter((c) => !c.classList.contains("midio-text-link"));
    const pool = primary.length > 0 ? primary : mainCands;
    let minTop = Infinity;
    for (let i = 0; i < pool.length; i += 1) {
      const t = getNavigationRect(pool[i]).top;
      if (t < minTop) minTop = t;
    }
    const topBand = pool.filter((c) => getNavigationRect(c).top <= minTop + 68);
    topBand.sort((a, b) => getNavigationRect(a).left - getNavigationRect(b).left);
    return topBand[0] || pool[0] || null;
  }

  function findBestDirectionalCandidate(fromEl, r0, pool, dir) {
    const cx0 = r0.left + r0.width / 2;
    const cy0 = r0.top + r0.height / 2;

    if (dir === "down" || dir === "up") {
      const valid = [];
      let minVGap = Infinity;

      for (let i = 0; i < pool.length; i += 1) {
        const cand = pool[i];
        if (cand === fromEl) continue;
        if (fromEl.contains(cand) || cand.contains(fromEl)) continue;

        const r1 = getNavigationRect(cand);
        const cx1 = r1.left + r1.width / 2;
        const cy1 = r1.top + r1.height / 2;
        if (dir === "down" && cy1 <= cy0 + 6) continue;
        if (dir === "up" && cy1 >= cy0 - 6) continue;

        const vOverlap = Math.max(0, Math.min(r0.bottom, r1.bottom) - Math.max(r0.top, r1.top));
        const minH = Math.max(12, Math.min(r0.height, r1.height));
        if (vOverlap > minH * 0.55) continue;

        const vGap =
          dir === "down"
            ? r1.top >= r0.bottom
              ? r1.top - r0.bottom
              : Math.max(0, cy1 - cy0 - r0.height * 0.25)
            : r1.bottom <= r0.top
              ? r0.top - r1.bottom
              : Math.max(0, cy0 - cy1 - r0.height * 0.25);

        const hOverlap = Math.max(0, Math.min(r0.right, r1.right) - Math.max(r0.left, r1.left));
        const minW = Math.max(12, Math.min(r0.width, r1.width));
        const dx = cx1 - cx0;
        const sameCol = hOverlap >= minW * 0.18 || Math.abs(dx) <= 48;
        const hEdgeGap = r1.left > r0.right ? r1.left - r0.right : r0.left > r1.right ? r0.left - r1.right : 0;

        if (vGap < minVGap) minVGap = vGap;
        valid.push({ cand, vGap, dx, sameCol, hEdgeGap });
      }

      if (valid.length === 0) return null;

      // Finn nærmeste radavstand blant kandidater i samme horisontale sone (<= 420 px sideavstand)
      // slik at en urelatert sidekolonne langt borte på skjermen ikke forstyrrer, mens verktøylinjer alltid fanges opp.
      let nearZoneMinVGap = Infinity;
      for (let i = 0; i < valid.length; i += 1) {
        if (valid[i].hEdgeGap <= 420 && valid[i].vGap < nearZoneMinVGap) {
          nearZoneMinVGap = valid[i].vGap;
        }
      }
      const refMinVGap = nearZoneMinVGap < Infinity ? nearZoneMinVGap : minVGap;
      const rowBandMax = refMinVGap + 38;

      // Trinn 1: Samme kolonne i neste radbånd (låser rutenett 100 % til rett kolonne opp og ned)
      let bestColEl = null;
      let bestColScore = Infinity;
      for (let i = 0; i < valid.length; i += 1) {
        const item = valid[i];
        if (!item.sameCol || item.vGap > rowBandMax) continue;
        const sc = item.vGap * 1.4 + Math.abs(item.dx) * 0.45;
        if (sc < bestColScore) {
          bestColScore = sc;
          bestColEl = item.cand;
        }
      }
      if (bestColEl) return bestColEl;

      // Trinn 2: Nærmeste kontroll i neste radbånd (fanger alltid opp mellomliggende kategorifaner, verktøylinjer og søkefelt!)
      let bestBandEl = null;
      let bestBandScore = Infinity;
      for (let i = 0; i < valid.length; i += 1) {
        const item = valid[i];
        if (item.vGap > rowBandMax) continue;
        const sc = item.hEdgeGap * 1.0 + Math.abs(item.dx) * 0.35 + item.vGap * 0.8;
        if (sc < bestBandScore) {
          bestBandScore = sc;
          bestBandEl = item.cand;
        }
      }
      if (bestBandEl) return bestBandEl;

      // Trinn 3: Generell retnings-fallback
      let bestAnyEl = null;
      let bestAnyScore = Infinity;
      for (let i = 0; i < valid.length; i += 1) {
        const item = valid[i];
        const sc = item.vGap * 2.2 + item.hEdgeGap * 0.85 + Math.abs(item.dx) * 0.22 + (item.sameCol ? -35 : 0);
        if (sc < bestAnyScore) {
          bestAnyScore = sc;
          bestAnyEl = item.cand;
        }
      }
      return bestAnyEl;
    }

    // Venstre / Høyre: 3-trinns søk (1: Samme rad -> 2: Nabospalte-kjegle -> 3: Nærliggende sone-fallback så man aldri låses fast)
    let bestRowEl = null;
    let bestRowScore = Infinity;
    let bestConeEl = null;
    let bestConeScore = Infinity;
    let bestFallbackEl = null;
    let bestFallbackScore = Infinity;

    for (let i = 0; i < pool.length; i += 1) {
      const cand = pool[i];
      if (cand === fromEl) continue;
      if (fromEl.contains(cand) || cand.contains(fromEl)) continue;

      const r1 = getNavigationRect(cand);
      const cx1 = r1.left + r1.width / 2;
      const cy1 = r1.top + r1.height / 2;
      const dx = cx1 - cx0;
      const dy = cy1 - cy0;

      if (dir === "right" && cx1 <= cx0 + 5) continue;
      if (dir === "left" && cx1 >= cx0 - 5) continue;

      const vOverlap = Math.max(0, Math.min(r0.bottom, r1.bottom) - Math.max(r0.top, r1.top));
      const minH = Math.max(12, Math.min(r0.height, r1.height));
      const sameRow = vOverlap >= minH * 0.22 || Math.abs(r1.top - r0.top) <= 44 || Math.abs(dy) <= 44;
      const hGap =
        dir === "right"
          ? r1.left >= r0.right
            ? r1.left - r0.right
            : Math.abs(dx) * 0.65
          : r1.right <= r0.left
            ? r0.left - r1.right
            : Math.abs(dx) * 0.65;
      const vEdgeGap = r1.top > r0.bottom ? r1.top - r0.bottom : r0.top > r1.bottom ? r0.top - r1.bottom : 0;

      if (sameRow && hGap <= 760) {
        const scRow = hGap + Math.abs(dy) * 0.75;
        if (scRow < bestRowScore) {
          bestRowScore = scRow;
          bestRowEl = cand;
        }
      }

      if (vEdgeGap <= 260 && Math.abs(dy) <= Math.max(290, Math.abs(dx) * 1.45)) {
        const scCone = hGap + Math.abs(dy) * 1.65;
        if (scCone < bestConeScore) {
          bestConeScore = scCone;
          bestConeEl = cand;
        }
      }

      if (Math.abs(dy) <= 500) {
        const scFb = hGap * 1.2 + Math.abs(dy) * 2.35;
        if (scFb < bestFallbackScore) {
          bestFallbackScore = scFb;
          bestFallbackEl = cand;
        }
      }
    }

    return bestRowEl || bestConeEl || bestFallbackEl;
  }

  function getOrderedHeaderCandidates(topHeader, candidates) {
    const list = candidates.filter((c) => topHeader.contains(c));
    list.sort((a, b) => {
      const ra = a.getBoundingClientRect();
      const rb = b.getBoundingClientRect();
      if (Math.abs(ra.top - rb.top) > 22) return ra.top - rb.top;
      return ra.left - rb.left;
    });
    return list;
  }

  function resolveUniformGridCellTarget(cell) {
    if (!cell || cell.classList?.contains("hidden")) return null;
    if (cell.tagName === "BUTTON" || cell.getAttribute("role") === "button") {
      return isElementVisible(cell) ? cell : null;
    }
    const btn = cell.querySelector("button:not([disabled]):not([data-tv-secondary]):not([data-tv-ignore]):not(.tv-kiosk-hide)");
    return btn && isElementVisible(btn) ? btn : null;
  }

  function countUniformGridCols(items) {
    const len = items ? items.length : 0;
    if (len <= 1) return 1;
    let cols = 1;
    const refTop = items[0].getBoundingClientRect().top;
    const probeLimit = Math.min(len, 10);
    for (let k = 1; k < probeLimit; k += 1) {
      if (Math.abs(items[k].getBoundingClientRect().top - refTop) <= 18) {
        cols += 1;
      } else {
        break;
      }
    }
    return cols;
  }

  function pickAlignedTargetInUniformGridEdge(targetGrid, fromEl, edge) {
    if (!targetGrid || !isElementVisible(targetGrid)) return null;
    const tItems = targetGrid.children;
    const tLen = tItems ? tItems.length : 0;
    if (tLen === 0) return null;

    const tCols = countUniformGridCols(tItems);
    const r0 = fromEl.getBoundingClientRect();
    const cx0 = r0.left + r0.width / 2;

    const candidateIndices = [];
    if (edge === "bottom") {
      const lastRowStart = Math.floor((tLen - 1) / tCols) * tCols;
      const colLimit = Math.min(tLen, tCols);
      for (let c = 0; c < colLimit; c += 1) {
        const idxInCol = lastRowStart + c < tLen ? lastRowStart + c : lastRowStart + c - tCols;
        if (idxInCol >= 0 && idxInCol < tLen) {
          candidateIndices.push(idxInCol);
        }
      }
    } else {
      const topLimit = Math.min(tLen, tCols);
      for (let c = 0; c < topLimit; c += 1) {
        candidateIndices.push(c);
      }
    }

    let bestTarget = null;
    let bestScore = Infinity;
    for (let i = 0; i < candidateIndices.length; i += 1) {
      const cell = tItems[candidateIndices[i]];
      const target = resolveUniformGridCellTarget(cell);
      if (!target) continue;
      const r1 = target.getBoundingClientRect();
      const cx1 = r1.left + r1.width / 2;
      const hOverlap = Math.max(0, Math.min(r0.right, r1.right) - Math.max(r0.left, r1.left));
      const score = Math.abs(cx1 - cx0) - hOverlap * 0.5;
      if (score < bestScore) {
        bestScore = score;
        bestTarget = target;
      }
    }
    return bestTarget;
  }

  function tryFindNextInUniformGrid(fromEl, dir) {
    if (!fromEl || !fromEl.closest) return null;
    const grid = fromEl.closest("#movies-continue-grid, #movies-catalog-grid, #movies-series-episodes-list, #ab-continue-grid, #ab-shelf-grid");
    if (!grid || grid.classList.contains("hidden")) return null;
    let cell = fromEl;
    while (cell && cell.parentElement !== grid) {
      cell = cell.parentElement;
    }
    if (!cell) return null;

    const items = grid.children;
    const len = items.length;
    if (len === 0) return null;
    const idx = Array.prototype.indexOf.call(items, cell);
    if (idx < 0) return null;

    const cols = countUniformGridCols(items);
    const colIdx = idx % cols;
    const gridId = grid.id;

    if (dir === "right") {
      const target = colIdx < cols - 1 && idx + 1 < len ? resolveUniformGridCellTarget(items[idx + 1]) : null;
      return { handled: true, target };
    }
    if (dir === "left") {
      const target = colIdx > 0 && idx - 1 >= 0 ? resolveUniformGridCellTarget(items[idx - 1]) : null;
      return { handled: true, target };
    }
    if (dir === "down") {
      if (idx + cols < len) {
        return { handled: true, target: resolveUniformGridCellTarget(items[idx + cols]) };
      }
      // «Fortsett der du slapp» -> sømløs O(1) kolonnejustert overgang rett ned til «Bokhylle» / plakatvegg
      if (gridId === "ab-continue-grid") {
        const shelfTarget = pickAlignedTargetInUniformGridEdge(document.getElementById("ab-shelf-grid"), fromEl, "top");
        if (shelfTarget) {
          return { handled: true, target: shelfTarget };
        }
        return { handled: false, target: null };
      }
      if (gridId === "movies-continue-grid") {
        const catalogTarget = pickAlignedTargetInUniformGridEdge(document.getElementById("movies-catalog-grid"), fromEl, "top");
        if (catalogTarget) {
          return { handled: true, target: catalogTarget };
        }
        return { handled: false, target: null };
      }
      const curRow = Math.floor(idx / cols);
      const lastRow = Math.floor((len - 1) / cols);
      if (curRow < lastRow) {
        return { handled: true, target: resolveUniformGridCellTarget(items[len - 1]) };
      }
      // I samlings-/seriemodalen lar vi Pil Ned på nederste rad falle videre til «Tilbake til oversikten»-knappen
      if (gridId === "movies-series-episodes-list") {
        return { handled: false, target: null };
      }
      // På nederste rad i hovedkatalogen (#ab-shelf-grid / #movies-catalog-grid) – bliv stående rent uten full DOM-skanning
      return { handled: true, target: null };
    }
    if (dir === "up") {
      if (idx - cols >= 0) {
        return { handled: true, target: resolveUniformGridCellTarget(items[idx - cols]) };
      }
      // Øverste rad i «Bokhylle» / plakatvegg -> hopp O(1) opp til tilsvarende kolonne i «Fortsett der du slapp» dersom synlig
      if (gridId === "ab-shelf-grid") {
        const contTarget = pickAlignedTargetInUniformGridEdge(document.getElementById("ab-continue-grid"), fromEl, "bottom");
        if (contTarget) {
          return { handled: true, target: contTarget };
        }
      } else if (gridId === "movies-catalog-grid") {
        const contTarget = pickAlignedTargetInUniformGridEdge(document.getElementById("movies-continue-grid"), fromEl, "bottom");
        if (contTarget) {
          return { handled: true, target: contTarget };
        }
      }
      // Øverste rad: fall tilbake til romlig søk opp til sesongknapper / Lukk / filterrad
      return { handled: false, target: null };
    }
    return null;
  }

  function findNextSpatialTarget(fromEl, dir) {
    activeRectCache = new Map();
    activeCardCache = new Map();
    try {
      const layer = getActiveFocusRoot();
      // O(1) 60 FPS hurtigsti for store plakat-, samlings-, serie- og lydbokrutenett (0 layout-thrashing)
      if ((layer.id === "root" || layer.id === "movies-series-drawer") && fromEl && fromEl.isConnected) {
        const fastGrid = tryFindNextInUniformGrid(fromEl, dir);
        if (fastGrid && fastGrid.handled) {
          return fastGrid.target;
        }
      }

      const candidates = getFocusableCandidates(layer.root);
      if (candidates.length === 0) return null;
      if (!fromEl || !isElementVisible(fromEl) || !layer.root.contains(fromEl)) {
        return candidates[0];
      }

      const r0 = getNavigationRect(fromEl);

      // Sone-separasjon på rot-nivå: Topplinjen (#midio-top-header-pill), Hovedinnholdet (<main>) og Bunnlinjen (#tv-remote-hint-bar)
      if (layer.id === "root") {
        const topHeader = document.getElementById("midio-top-header-pill");
        const mainContent = document.querySelector("main");
        const hintCands = hintBarEl ? getOrderedHeaderCandidates(hintBarEl, candidates) : [];
        if (topHeader && mainContent) {
          const inHeader = topHeader.contains(fromEl);
          const inMain = mainContent.contains(fromEl);
          const inHintBar = Boolean(hintBarEl && hintBarEl.contains(fromEl));

          if (inHeader) {
            const headerCands = getOrderedHeaderCandidates(topHeader, candidates);
            const curIdx = headerCands.indexOf(fromEl);
            if (dir === "right") {
              return curIdx >= 0 && curIdx + 1 < headerCands.length ? headerCands[curIdx + 1] : null;
            }
            if (dir === "left") {
              return curIdx > 0 ? headerCands[curIdx - 1] : null;
            }
            if (dir === "down") {
              const rHeaderEl = fromEl.getBoundingClientRect();
              const lowerHeaderCands = headerCands.filter((c) => c.getBoundingClientRect().top >= rHeaderEl.bottom - 4);
              if (lowerHeaderCands.length > 0) {
                const inLowerHeader = findBestDirectionalCandidate(fromEl, rHeaderEl, lowerHeaderCands, "down");
                if (inLowerHeader) return inLowerHeader;
              }
              if (fromEl.classList.contains("main-view-tab") && !fromEl.classList.contains("is-active")) {
                fromEl.click();
              }
              return pickFirstPrimaryMainTarget(mainContent, null);
            }
            if (dir === "up") {
              const rHeaderEl = fromEl.getBoundingClientRect();
              const upperHeaderCands = headerCands.filter((c) => c.getBoundingClientRect().bottom <= rHeaderEl.top + 4);
              if (upperHeaderCands.length > 0) {
                const inUpper = findBestDirectionalCandidate(fromEl, rHeaderEl, upperHeaderCands, "up");
                if (inUpper) return inUpper;
              }
              // Hurtighopp: Trykk Opp fra topplinjen for å hoppe rett til bunnlinjen (A− / A+ / Klassisk TV-hvileskjerm)!
              return hintCands[0] || null;
            }
          }

          if (inMain) {
            const mainCands = candidates.filter((c) => mainContent.contains(c));
            if (dir === "left" || dir === "right") {
              return findBestDirectionalCandidate(fromEl, r0, mainCands, dir);
            }
            if (dir === "down") {
              const downInMain = findBestDirectionalCandidate(fromEl, r0, mainCands, "down");
              if (downInMain) return downInMain;
              // Nederst i hovedinnholdet -> gå rett ned til bunnlinjen (A− / A+ / Klassisk TV-hvileskjerm)
              return hintCands[0] || null;
            }
            if (dir === "up") {
              const upInMain = findBestDirectionalCandidate(fromEl, r0, mainCands, "up");
              if (upInMain) return upInMain;
              window.scrollTo(0, 0);
              const activeTab =
                topHeader.querySelector(".main-view-tab.is-active") ||
                topHeader.querySelector(".main-view-tab");
              if (activeTab && isElementVisible(activeTab)) return activeTab;
              const headerCands = getOrderedHeaderCandidates(topHeader, candidates);
              return headerCands[0] || null;
            }
          }

          if (inHintBar) {
            const curIdx = hintCands.indexOf(fromEl);
            if (dir === "right") {
              return curIdx >= 0 && curIdx + 1 < hintCands.length ? hintCands[curIdx + 1] : null;
            }
            if (dir === "left") {
              return curIdx > 0 ? hintCands[curIdx - 1] : null;
            }
            if (dir === "up") {
              const mainCands = candidates.filter((c) => mainContent.contains(c));
              if (mainCands.length > 0) {
                const upMain = findBestDirectionalCandidate(fromEl, r0, mainCands, "up");
                if (upMain) return upMain;
                return mainCands[mainCands.length - 1];
              }
              const activeTab =
                topHeader.querySelector(".main-view-tab.is-active") ||
                topHeader.querySelector(".main-view-tab");
              return activeTab && isElementVisible(activeTab) ? activeTab : null;
            }
            if (dir === "down") {
              window.scrollTo(0, 0);
              const activeTab =
                topHeader.querySelector(".main-view-tab.is-active") ||
                topHeader.querySelector(".main-view-tab");
              if (activeTab && isElementVisible(activeTab)) return activeTab;
              const headerCands = getOrderedHeaderCandidates(topHeader, candidates);
              return headerCands[0] || null;
            }
          }
        }
      }

      return findBestDirectionalCandidate(fromEl, r0, candidates, dir);
    } finally {
      activeRectCache = null;
      activeCardCache = null;
    }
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
        // Ved «✓ Ferdig» i søkemodalen: flytt fokus rett ned til første søketreff så OK starter filmen/lydboken/kanalen med en gang!
        if (target.id === "global-search-input") {
          const firstHit = document.querySelector("#global-search-results button");
          if (firstHit && isElementVisible(firstHit)) {
            if (returnFocusStack.length > 0 && returnFocusStack[returnFocusStack.length - 1] === target) {
              returnFocusStack.pop();
            }
            lastActiveLayerId = "global-search-modal";
            setFocusElement(firstHit);
            return;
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

    if (el.classList.contains("main-view-tab")) {
      if (!el.classList.contains("is-active")) {
        el.click();
        setFocusElement(el, { scroll: false });
      } else {
        const mainContent = document.querySelector("main");
        const firstMain = mainContent ? pickFirstPrimaryMainTarget(mainContent, null) : null;
        if (firstMain) setFocusElement(firstMain);
      }
      return;
    }

    el.click();
    if (el.id === "open-global-search-btn" || el.id === "quick-open-search-btn") {
      setTimeout(() => {
        const gsInp = document.querySelector("#global-search-modal input[type='search'], #global-search-modal input[type='text']");
        if (gsInp && isElementVisible(gsInp)) {
          openVirtualKeyboard(gsInp);
        } else {
          ensureValidFocus();
        }
      }, 65);
      return;
    }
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

    const openDetails = currentEl?.closest?.("details[open]");
    if (openDetails) {
      const sum = openDetails.querySelector(":scope > summary");
      if (sum && currentEl !== sum && !sum.contains(currentEl)) {
        openDetails.open = false;
        setFocusElement(sum, { scroll: false });
        return;
      }
    }

    const layer = getActiveFocusRoot();
    if (layer.id !== "root") {
      const closeBtn =
        layer.root.querySelector("[data-close-modal], [data-close-popover]") ||
        layer.root.querySelector(
          "#close-fullscreen-player-btn, #help-close-btn, #close-theme-modal-btn, #close-customize-home-btn, #ab-modal-close-btn, #movie-modal-close-btn, #movie-detail-close-btn, #movies-series-drawer-close"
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
    // Tilstandsløst motkilde-vern (kun dersom både DOM og CEC skulle fyre innen 200 ms i miljøer uten EVIOCGRAB)
    if (source === "dom" || source === "cec") {
      if (cmd === lastHandledKey && source !== lastHandledSource && now - lastHandledTs < 200) {
        return;
      }
      lastHandledKey = cmd;
      lastHandledSource = source;
      lastHandledTs = now;
    }
    wakeHintBarBriefly();

    if (cmd === "up" || cmd === "down" || cmd === "left" || cmd === "right") {
      if (editingSliderEl && isElementVisible(editingSliderEl)) {
        stepSliderValue(editingSliderEl, cmd);
        return;
      }
      const cur = ensureValidFocus();
      const next = findNextSpatialTarget(cur, cmd);
      if (next) {
        setFocusElement(next);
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
  function mapDomKeyToRemoteCmd(ev, typingDirectly) {
    const key = ev.key || "";
    const kc = ev.keyCode || 0;
    if (key === "ArrowUp") return "up";
    if (key === "ArrowDown") return "down";
    if (key === "ArrowLeft" && !typingDirectly) return "left";
    if (key === "ArrowRight" && !typingDirectly) return "right";
    if ((key === "Enter" || key === "Select") && !typingDirectly) return "select";
    if (
      key === "Escape" ||
      key === "BrowserBack" ||
      key === "GoBack" ||
      key === "XF86Back" ||
      kc === 461 ||
      (key === "Backspace" && !typingDirectly)
    ) {
      return "back";
    }
    if (key === "MediaPlayPause") return "play_pause";
    if (key === "MediaStop") return "stop";
    if ((key === "MediaTrackNext" || key === "ChannelUp" || key === "PageUp") && !typingDirectly) return "channel_up";
    if ((key === "MediaTrackPrevious" || key === "ChannelDown" || key === "PageDown") && !typingDirectly) return "channel_down";
    if (key === "ColorF0Red" || key === "F1" || kc === 403) return "f_red";
    if (key === "ColorF1Green" || key === "F2" || kc === 404) return "f_green";
    if (key === "ColorF2Yellow" || key === "F3" || kc === 405) return "f_yellow";
    if (key === "ColorF3Blue" || key === "F4" || kc === 406) return "f_blue";
    if (/^[0-9]$/.test(key) && !typingDirectly) return "num_" + key;
    return "";
  }

  function onGlobalKeyUp(ev) {
    const cmd = mapDomKeyToRemoteCmd(ev, false);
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

    const cmd = mapDomKeyToRemoteCmd(ev, typingDirectly);
    if (!cmd) return;

    ev.preventDefault();
    const now = performance.now();
    const isNavRepeatAllowed = cmd === "up" || cmd === "down" || cmd === "left" || cmd === "right";
    if (ev.repeat) {
      // Ignorer falsk 500 ms Linux rc_core autorepeat som fyres før HDMI-CEC sin 550 ms slippgrense ved enkeltklikk
      if (!isNavRepeatAllowed) return;
      const heldStart = domHeldSince.get(cmd);
      if (heldStart === undefined || now - heldStart < 600) {
        return;
      }
      const prevRep = domLastRepeatTs.get(cmd) || 0;
      if (now - prevRep < 115) {
        return;
      }
      domLastRepeatTs.set(cmd, now);
    } else {
      domHeldSince.set(cmd, now);
      domLastRepeatTs.delete(cmd);
    }

    dispatchRemoteCommand(cmd, "dom");
  }

  // --- Vedvarende Sanntids SSE-strøm (/api/player/tv/remote-stream) med automatisk gjenoppkobling og Long-Poll-fallback ---
  function startCecRealtimeStream() {
    if (!enabled) return;
    if (sseReconnectTimer) {
      clearTimeout(sseReconnectTimer);
      sseReconnectTimer = null;
    }
    if (typeof window.EventSource === "function") {
      if (remoteEventSource) return;
      try {
        const url = "/api/player/tv/remote-stream?since=" + encodeURIComponent(String(remoteSeq));
        const es = new window.EventSource(url);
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
            } else if (
              payload.type === "browser_cmd" &&
              payload.action === "navigate" &&
              payload.payload &&
              typeof payload.payload.url === "string" &&
              payload.payload.url.startsWith("https://")
            ) {
              const targetStreamUrl = payload.payload.url;
              setTimeout(() => {
                if (window.location.hostname === "127.0.0.1" || window.location.hostname === "localhost") {
                  window.location.href = targetStreamUrl;
                }
              }, 320);
            }
          } catch (_e) {
            // Ignorer korrupt frame
          }
        };
        es.onerror = () => {
          if (!enabled) return;
          // Ved HTTP 502/503 under omstart lukker nettleseren EventSource permanent (CLOSED === 2) – tving ny tilkobling!
          if (es.readyState === 2) {
            try {
              es.close();
            } catch (_e) {
              // Ignorer
            }
            if (remoteEventSource === es) {
              remoteEventSource = null;
            }
            if (!sseReconnectTimer) {
              sseReconnectTimer = setTimeout(() => {
                sseReconnectTimer = null;
                startCecRealtimeStream();
              }, 700);
            }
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

  let hintIdleFadeTimer = null;

  function wakeHintBarBriefly() {
    if (!hintBarEl) return;
    hintBarEl.style.opacity = "0.95";
    if (hintIdleFadeTimer) clearTimeout(hintIdleFadeTimer);
    hintIdleFadeTimer = setTimeout(() => {
      if (hintBarEl) hintBarEl.style.opacity = "0.32";
    }, 5500);
  }

  function ensureHintBar() {
    if (hintBarEl) {
      hintBarEl.classList.remove("hidden");
      wakeHintBarBriefly();
      return;
    }
    hintBarEl = document.createElement("div");
    hintBarEl.id = "tv-remote-hint-bar";
    hintBarEl.setAttribute("data-tv-ignore", "1");
    hintBarEl.className =
      "fixed bottom-2.5 left-1/2 z-[90] flex max-w-[94vw] -translate-x-1/2 items-center gap-3 rounded-full border border-white/12 bg-[#0b0d13]/95 px-4 py-1.5 text-[11px] font-bold text-zinc-300 shadow-2xl";

    const makeLegend = (dotCls, badgeTxt, labelTxt, onClickFn) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.setAttribute("data-tv-ignore", "1");
      btn.className = "inline-flex shrink-0 items-center gap-1.5 rounded-full px-1.5 py-0.5 hover:text-white";
      if (dotCls) {
        const dot = document.createElement("span");
        dot.className = "inline-block h-2 w-2 rounded-full " + dotCls;
        btn.appendChild(dot);
      } else if (badgeTxt) {
        const b = document.createElement("span");
        b.className = "rounded border border-white/15 bg-white/[0.07] px-1.5 py-0.2 font-mono text-[10px] font-extrabold text-amber-300";
        b.textContent = badgeTxt;
        btn.appendChild(b);
      }
      const txt = document.createElement("span");
      txt.textContent = labelTxt;
      btn.appendChild(txt);
      if (onClickFn) btn.addEventListener("click", onClickFn);
      return btn;
    };

    hintBarEl.appendChild(makeLegend("", "OK", tx("Velg", "Select"), activateFocusedElement));
    hintBarEl.appendChild(makeLegend("", "↩", tx("Tilbake", "Back"), handleBackAction));
    if (!document.getElementById("lock-app-root")) {
      hintBarEl.appendChild(makeLegend("bg-rose-500", "", tx("Spiller nå", "Now Playing"), () => triggerColorShortcut("f_red")));
      hintBarEl.appendChild(makeLegend("bg-emerald-500", "", tx("Høyttalere", "Speakers"), () => triggerColorShortcut("f_green")));
      hintBarEl.appendChild(makeLegend("bg-amber-400", "", tx("Lyd & EQ", "Sound & EQ"), () => triggerColorShortcut("f_yellow")));
      hintBarEl.appendChild(makeLegend("bg-sky-400", "", tx("Søk", "Search"), () => triggerColorShortcut("f_blue")));
    }

    if (!isTvKiosk) {
      const exitTestBtn = document.createElement("button");
      exitTestBtn.type = "button";
      exitTestBtn.setAttribute("data-tv-ignore", "1");
      exitTestBtn.className =
        "ml-1 rounded-full border border-white/15 bg-white/[0.07] px-2.5 py-0.5 text-[10px] font-bold text-zinc-300 hover:bg-white/15";
      exitTestBtn.textContent = tx("Avslutt", "Exit");
      exitTestBtn.addEventListener("click", () => disableRemoteMode());
      hintBarEl.appendChild(exitTestBtn);
    }

    document.body.appendChild(hintBarEl);
    wakeHintBarBriefly();

    // Legg TV-størrelse (A− / A+) og «Bytt til klassisk TV-hvileskjerm» ryddig inn i ☰ Hurtigmenyen øverst til høyre
    if (isTvKiosk && !document.getElementById("tv-kiosk-quick-zoom-row")) {
      const quickPop = document.getElementById("quick-prefs-popover");
      if (quickPop) {
        const qBox = document.createElement("div");
        qBox.id = "tv-kiosk-quick-zoom-row";
        qBox.className = "mt-2 space-y-1.5 rounded-2xl border border-amber-400/25 bg-amber-500/10 p-2.5";

        const qRow = document.createElement("div");
        qRow.className = "flex items-center justify-between gap-2";
        const qTitle = document.createElement("span");
        qTitle.className = "text-[11px] font-extrabold text-amber-100";
        qTitle.textContent = tx("TV-størrelse", "TV Scale");

        const qCtrls = document.createElement("div");
        qCtrls.className = "inline-flex items-center gap-1";
        const qMinus = document.createElement("button");
        qMinus.type = "button";
        qMinus.className = "rounded-lg border border-white/15 bg-black/45 px-2.5 py-1 text-xs font-extrabold text-white hover:bg-white/15";
        qMinus.textContent = "A−";
        qMinus.addEventListener("click", () => applyStoredTvZoom(-1));

        const qVal = document.createElement("span");
        qVal.id = "tv-kiosk-menu-zoom-label";
        qVal.className = "min-w-[2.8rem] text-center font-mono text-[11px] font-extrabold text-amber-300";
        qVal.textContent = "100%";

        const qPlus = document.createElement("button");
        qPlus.type = "button";
        qPlus.className = "rounded-lg border border-white/15 bg-black/45 px-2.5 py-1 text-xs font-extrabold text-white hover:bg-white/15";
        qPlus.textContent = "A+";
        qPlus.addEventListener("click", () => applyStoredTvZoom(1));

        qCtrls.appendChild(qMinus);
        qCtrls.appendChild(qVal);
        qCtrls.appendChild(qPlus);
        qRow.appendChild(qTitle);
        qRow.appendChild(qCtrls);
        qBox.appendChild(qRow);

        const classicBtn = document.createElement("button");
        classicBtn.type = "button";
        classicBtn.className =
          "w-full rounded-xl border border-white/15 bg-black/40 px-3 py-1.5 text-center text-[11px] font-extrabold text-amber-200 hover:bg-white/15";
        classicBtn.textContent = tx("Bytt til klassisk TV-hvileskjerm", "Switch to Classic TV Standby");
        classicBtn.addEventListener("click", switchBackToClassicHud);
        qBox.appendChild(classicBtn);

        quickPop.insertBefore(qBox, quickPop.children[1] || null);
      }
    }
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
    lastHandledKey = "";
    lastHandledSource = "";
    lastHandledTs = -9999;
    lastFocusMemory = null;
    if (sseReconnectTimer) {
      clearTimeout(sseReconnectTimer);
      sseReconnectTimer = null;
    }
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
    syncFocus: () => (enabled ? ensureValidFocus() : null),
    focusElement: (el, opts) => {
      if (!enabled || !el || !isElementVisible(el)) return null;
      ensureValidFocus();
      setFocusElement(el, opts || {});
      return currentEl;
    },
  };

  if (wantInitialRemote) {
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", enableRemoteMode, { once: true });
    } else {
      enableRemoteMode();
    }
  }
})();

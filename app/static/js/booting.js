/* Midio Oppstarts- og Oppgraderingsskjerm (Nginx 502/503/504 -> auto-reload ved /healthz 200 OK, 100 % 'self' CSP) */
(() => {
  "use strict";

  function detectIsEnglish() {
    try {
      const saved = window.localStorage.getItem("midio_lang");
      if (saved === "en") return true;
      if (saved === "nb") return false;
    } catch (_e) {}
    const nav = String(navigator.language || "").toLowerCase();
    return Boolean(nav && !nav.startsWith("nb") && !nav.startsWith("nn") && !nav.startsWith("no"));
  }

  const isEn = detectIsEnglish();
  document.documentElement.setAttribute("lang", isEn ? "en" : "nb");
  document.title = isEn ? "Midio – Starting..." : "Midio – Starter...";

  const headlineEl = document.getElementById("booting-headline");
  const subEl = document.getElementById("booting-sub");
  if (isEn) {
    if (headlineEl) headlineEl.textContent = "Starting Midio Hi-Fi & Room Hub...";
    if (subEl) subEl.textContent = "This page will open automatically as soon as all services are ready.";
  }

  let checking = false;
  async function checkReady() {
    if (checking) return;
    checking = true;
    try {
      const ctrl = typeof AbortController === "function" ? new AbortController() : null;
      const timer = ctrl ? setTimeout(() => ctrl.abort(), 1400) : null;
      const resp = await fetch(`/healthz?t=${Date.now()}`, {
        method: "GET",
        cache: "no-store",
        credentials: "same-origin",
        signal: ctrl ? ctrl.signal : undefined,
      });
      if (timer) clearTimeout(timer);
      if (resp.ok) {
        const data = await resp.json().catch(() => ({}));
        if (data && data.ok) {
          if (headlineEl) {
            headlineEl.textContent = isEn ? "Midio is ready – opening..." : "Midio er klar – åpner...";
          }
          window.location.reload();
          return;
        }
      }
    } catch (_e) {
      // Tjenesten starter fortsatt opp
    } finally {
      checking = false;
    }
  }

  setInterval(checkReady, 1500);
  setTimeout(checkReady, 700);
})();

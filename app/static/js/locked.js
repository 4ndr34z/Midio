"use strict";

(() => {
  const root = document.getElementById("lock-app-root");
  const form = document.getElementById("access-unlock-form");
  const pinInput = document.getElementById("access-unlock-pin");
  const errEl = document.getElementById("access-unlock-error");
  const submitBtn = document.getElementById("access-unlock-submit");
  const csrfMeta = document.querySelector('meta[name="csrf-token"]');

  let lockoutTimer = null;

  function getCsrfToken() {
    return (csrfMeta && csrfMeta.getAttribute("content")) || "";
  }

  function formatWait(sec) {
    const s = Math.max(1, Math.ceil(Number(sec) || 0));
    const isEn = (document.body.dataset.lang || "nb") === "en";
    if (s < 60) {
      return isEn ? `${s}s` : `${s} sek`;
    }
    const m = Math.floor(s / 60);
    const r = s % 60;
    if (r === 0) {
      return isEn ? `${m}m` : `${m} min`;
    }
    return isEn ? `${m}m ${r}s` : `${m} min ${r} sek`;
  }

  function showError(msg) {
    if (!errEl) return;
    errEl.textContent = msg;
    errEl.classList.remove("hidden");
  }

  function clearError() {
    if (!errEl) return;
    errEl.textContent = "";
    errEl.classList.add("hidden");
  }

  function stopLockoutCountdown() {
    if (lockoutTimer) {
      clearInterval(lockoutTimer);
      lockoutTimer = null;
    }
    if (submitBtn) submitBtn.disabled = false;
    if (pinInput) pinInput.disabled = false;
  }

  function startLockoutCountdown(seconds, baseMsg) {
    stopLockoutCountdown();
    let remaining = Math.max(0, Math.ceil(Number(seconds) || 0));
    if (remaining <= 0) return;

    const isEn = (document.body.dataset.lang || "nb") === "en";
    const renderTick = () => {
      if (remaining <= 0) {
        stopLockoutCountdown();
        clearError();
        if (pinInput) pinInput.focus();
        return;
      }
      if (submitBtn) submitBtn.disabled = true;
      if (pinInput) pinInput.disabled = true;
      const waitTxt = formatWait(remaining);
      const msg = baseMsg
        ? `${baseMsg} (${waitTxt})`
        : isEn
          ? `Too many failed attempts. Please wait ${waitTxt}.`
          : `For mange feil forsøk. Vent ${waitTxt} før du prøver igjen.`;
      showError(msg);
      remaining -= 1;
    };

    renderTick();
    lockoutTimer = setInterval(renderTick, 1000);
  }

  const initialRetry = Number(root?.dataset.retryAfter || 0);
  if (initialRetry > 0) {
    startLockoutCountdown(initialRetry, "");
  }

  window.addEventListener("DOMContentLoaded", () => {
    window.requestAnimationFrame(() => {
      setTimeout(() => {
        if (window.MidioI18n?.dismissBootSplash) {
          window.MidioI18n.dismissBootSplash();
        } else {
          document.getElementById("midio-boot-splash")?.classList.add("is-hidden");
        }
      }, 120);
    });
  });

  if (form && pinInput) {
    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      if (lockoutTimer) return;
      clearError();
      const pin = pinInput.value.trim();
      if (!pin) {
        pinInput.focus();
        return;
      }

      if (submitBtn) submitBtn.disabled = true;
      try {
        const resp = await fetch("/api/access/unlock", {
          method: "POST",
          credentials: "same-origin",
          headers: {
            "Content-Type": "application/json",
            "X-CSRF-Token": getCsrfToken(),
          },
          body: JSON.stringify({ pin }),
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || !data.ok) {
          const retrySec = Number(data.retry_after_sec || 0);
          if (retrySec > 0) {
            pinInput.value = "";
            startLockoutCountdown(retrySec, "");
            return;
          }
          showError(data.error || "Feil PIN.");
          pinInput.select();
          pinInput.focus();
          return;
        }
        window.location.replace("/");
      } catch (_err) {
        showError("Kunne ikke kontakte Midio. Prøv igjen.");
      } finally {
        if (!lockoutTimer && submitBtn) submitBtn.disabled = false;
      }
    });
  }
})();

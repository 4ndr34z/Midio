"use strict";

(() => {
  const form = document.getElementById("access-unlock-form");
  const pinInput = document.getElementById("access-unlock-pin");
  const errEl = document.getElementById("access-unlock-error");
  const submitBtn = document.getElementById("access-unlock-submit");
  const csrfMeta = document.querySelector('meta[name="csrf-token"]');

  function getCsrfToken() {
    return (csrfMeta && csrfMeta.getAttribute("content")) || "";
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

  document.querySelectorAll("[data-lang-btn]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const code = btn.getAttribute("data-lang-btn");
      if (!code || !window.MidioI18n) return;
      window.MidioI18n.setLang(code);
      document.querySelectorAll("[data-lang-btn]").forEach((b) => {
        const active = b.getAttribute("data-lang-btn") === code;
        b.className = active
          ? "lang-btn rounded-lg px-2 py-1 transition bg-amber-500 text-zinc-950 shadow"
          : "lang-btn rounded-lg px-2 py-1 transition text-zinc-400 hover:text-white";
      });
    });
  });

  if (form && pinInput) {
    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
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
          showError(data.error || "Feil PIN.");
          pinInput.select();
          pinInput.focus();
          return;
        }
        window.location.replace("/");
      } catch (_err) {
        showError("Kunne ikke kontakte Midio. Prøv igjen.");
      } finally {
        if (submitBtn) submitBtn.disabled = false;
      }
    });
  }
})();

/* Midio Enhetsinnlogging & Innloggingsramme-hjelper (kjører i alle rammer inkl. Apple ID idmsa.apple.com, Amazon EU og Disney SSO)
 * - Oppdager innloggings- og 2FA/engangskode-skjemaer både i hovedside og kryss-domene iframes
 * - Utfører 1-stegs, 2-stegs (E-post -> Fortsett -> Passord) og 6-sifret OTP-utfylling med ekte CDP-tastetrykk
 * - Gir også TV-fjernkontrollen piltast-fokus inne i kryss-domene innloggings-iframes (f.eks. tv.apple.com -> idmsa.apple.com)
 */
(function () {
  "use strict";

  const IS_SUBFRAME = window.top !== window.self;
  let lastReportedStage = "";
  let subFocusIdx = -1;
  let subFocusedEl = null;
  let step2CheckTimer = null;

  function isVisibleInputOrBtn(el) {
    if (!el || el.disabled || el.getAttribute("aria-disabled") === "true" || el.getAttribute("aria-hidden") === "true") {
      return false;
    }
    const tag = (el.tagName || "").toLowerCase();
    if (tag === "input" && (el.type || "").toLowerCase() === "hidden") return false;
    const r = el.getBoundingClientRect();
    if (r.width < 18 || r.height < 16) return false;
    const vw = window.innerWidth || 800;
    const vh = window.innerHeight || 600;
    if (r.bottom < 0 || r.top > vh + 40 || r.right < 0 || r.left > vw + 40) return false;
    const st = window.getComputedStyle(el);
    if (!st || st.display === "none" || st.visibility === "hidden" || parseFloat(st.opacity || "1") <= 0.05) {
      return false;
    }
    return true;
  }

  function inspectAuthFields() {
    const inputs = Array.from(document.querySelectorAll("input")).filter(isVisibleInputOrBtn);
    let userField = null;
    let passField = null;
    const otpFields = [];

    for (let i = 0; i < inputs.length; i += 1) {
      const inp = inputs[i];
      const tp = (inp.type || "text").toLowerCase();
      if (["button", "submit", "checkbox", "radio", "range", "file", "image", "reset"].includes(tp)) {
        continue;
      }
      const idn = (
        (inp.id || "") +
        " " +
        (inp.name || "") +
        " " +
        (inp.getAttribute("autocomplete") || "") +
        " " +
        (inp.getAttribute("placeholder") || "") +
        " " +
        (inp.getAttribute("aria-label") || "") +
        " " +
        (inp.getAttribute("data-testid") || "")
      ).toLowerCase();

      if (tp === "password") {
        if (!passField) passField = inp;
        continue;
      }

      const maxLen = Number(inp.getAttribute("maxlength") || 0);
      const isOtpSingleBox =
        maxLen === 1 &&
        (tp === "tel" || tp === "number" || tp === "text" || (inp.getAttribute("inputmode") || "").toLowerCase() === "numeric");
      const isOtpField =
        isOtpSingleBox ||
        idn.includes("one-time-code") ||
        idn.includes("otp") ||
        idn.includes("totp") ||
        idn.includes("mfa") ||
        idn.includes("verification") ||
        idn.includes("verifycode") ||
        idn.includes("bekreftelseskode") ||
        idn.includes("engangskode") ||
        idn.includes("passcode") ||
        idn.includes("char0");

      if (isOtpField) {
        otpFields.push(inp);
        continue;
      }

      const isSearch =
        tp === "search" ||
        (idn.includes("search") && !idn.includes("email") && !idn.includes("account")) ||
        (idn.includes("søk") && !idn.includes("epost"));
      if (isSearch) continue;

      const isUserLike =
        tp === "email" ||
        tp === "tel" ||
        idn.includes("email") ||
        idn.includes("e-post") ||
        idn.includes("epost") ||
        idn.includes("user") ||
        idn.includes("account") ||
        idn.includes("apple") ||
        idn.includes("ap_email") ||
        idn.includes("login") ||
        idn.includes("signin") ||
        idn.includes("bruker") ||
        idn.includes("mobil");

      if (isUserLike && !userField) {
        userField = inp;
      } else if (!userField && tp === "text" && (passField || isLikelyAuthUrl())) {
        userField = inp;
      }
    }

    let stage = "";
    if (otpFields.length > 0) stage = "otp";
    else if (userField && passField) stage = "both";
    else if (passField) stage = "password";
    else if (userField && isLikelyAuthUrl()) stage = "username";
    else if (userField && findAuthSubmitButton()) stage = "username";

    return { stage, userField, passField, otpFields };
  }

  function isLikelyAuthUrl() {
    const h = (window.location.hostname || "").toLowerCase();
    const p = (window.location.pathname || "").toLowerCase();
    return (
      h.includes("idmsa.apple.com") ||
      h.includes("account.apple.com") ||
      h.includes("innlogging.nrk.no") ||
      h.includes("my.disney.com") ||
      p.includes("/signin") ||
      p.includes("/ap/signin") ||
      p.includes("/login") ||
      p.includes("/logginn") ||
      p.includes("/auth") ||
      p.includes("/identity")
    );
  }

  function findAuthSubmitButton() {
    const selectors = [
      "#signInSubmit",
      "#continue",
      "input#continue",
      "#sign-in",
      "button#sign-in",
      "button[type='submit']",
      "input[type='submit']",
      "[data-uia*='login-submit']",
      "[data-uia*='submit']",
      "[data-testid*='submit']",
      "[data-testid*='continue']",
      "[data-testid*='login']",
    ];
    for (let i = 0; i < selectors.length; i += 1) {
      const el = document.querySelector(selectors[i]);
      if (el && isVisibleInputOrBtn(el)) return el;
    }
    const buttons = Array.from(document.querySelectorAll("button, [role='button'], input[type='button']"));
    for (let i = 0; i < buttons.length; i += 1) {
      const b = buttons[i];
      if (!isVisibleInputOrBtn(b)) continue;
      const txt = ((b.textContent || "") + " " + (b.value || "") + " " + (b.getAttribute("aria-label") || "")).trim().toLowerCase();
      if (
        txt === "fortsett" ||
        txt === "continue" ||
        txt === "logg inn" ||
        txt === "logg på" ||
        txt === "sign in" ||
        txt === "neste" ||
        txt === "next" ||
        txt === "bekreft" ||
        txt === "verify"
      ) {
        return b;
      }
    }
    return null;
  }

  function findPasskeyOrCodeButton() {
    const nodes = Array.from(document.querySelectorAll("button, a[href], [role='button'], input[type='button'], input[type='submit']"));
    for (let i = 0; i < nodes.length; i += 1) {
      const b = nodes[i];
      if (!isVisibleInputOrBtn(b)) continue;
      const txt = ((b.textContent || "") + " " + (b.value || "") + " " + (b.getAttribute("aria-label") || "")).trim().toLowerCase();
      if (
        txt.includes("passkey") ||
        txt.includes("passnøkkel") ||
        txt.includes("sign-in code") ||
        txt.includes("innloggingskode") ||
        txt.includes("bruk en kode") ||
        txt.includes("vipps") ||
        txt.includes("qr")
      ) {
        return b;
      }
    }
    return null;
  }

  function clearInputValueCompat(el) {
    if (!el) return;
    try {
      el.focus({ preventScroll: true });
      const proto = Object.getPrototypeOf(el);
      const desc =
        Object.getOwnPropertyDescriptor(proto, "value") ||
        Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value");
      if (desc && typeof desc.set === "function") {
        desc.set.call(el, "");
      } else {
        el.value = "";
      }
      el.dispatchEvent(new Event("input", { bubbles: true }));
    } catch (_e) {}
  }

  function askBgTypeIntoFocused(text, pressEnterAfter) {
    return new Promise((resolve) => {
      try {
        chrome.runtime.sendMessage(
          {
            type: "auth_cdp_type",
            text: String(text || ""),
            pressEnter: Boolean(pressEnterAfter),
          },
          (resp) => {
            void chrome.runtime.lastError;
            resolve(Boolean(resp && resp.ok));
          }
        );
      } catch (_e) {
        resolve(false);
      }
    });
  }

  function triggerSubmit(fieldEl) {
    const btn = findAuthSubmitButton();
    if (btn) {
      setTimeout(() => {
        try {
          btn.click();
        } catch (_e) {}
      }, 90);
      return true;
    }
    if (fieldEl && fieldEl.form && typeof fieldEl.form.requestSubmit === "function") {
      setTimeout(() => {
        try {
          fieldEl.form.requestSubmit();
        } catch (_e) {}
      }, 90);
      return true;
    }
    return false;
  }

  async function fillFieldWithTrustedCdp(el, value, shouldSubmit) {
    if (!el) return false;
    clearInputValueCompat(el);
    try {
      el.focus({ preventScroll: true });
    } catch (_e) {}
    await new Promise((r) => setTimeout(r, 45));
    const clickedBtn = shouldSubmit ? findAuthSubmitButton() : null;
    await askBgTypeIntoFocused(value, Boolean(shouldSubmit && !clickedBtn));
    if (shouldSubmit && clickedBtn) {
      setTimeout(() => {
        try {
          clickedBtn.click();
        } catch (_e) {}
      }, 110);
    } else if (shouldSubmit) {
      triggerSubmit(el);
    }
    return true;
  }

  async function tryConsumeStep2Password() {
    const info = inspectAuthFields();
    if (!info.passField) return;
    chrome.runtime.sendMessage({ type: "auth_consume_step2_password" }, async (resp) => {
      void chrome.runtime.lastError;
      if (resp && resp.ok && resp.password) {
        await fillFieldWithTrustedCdp(info.passField, resp.password, true);
      }
    });
  }

  function reportAuthStatusIfChanged() {
    const info = inspectAuthFields();
    if (info.stage !== lastReportedStage) {
      lastReportedStage = info.stage;
      try {
        chrome.runtime.sendMessage(
          {
            type: "auth_state_report",
            stage: info.stage,
            isSubframe: IS_SUBFRAME,
            host: window.location.hostname || "",
          },
          () => void chrome.runtime.lastError
        );
      } catch (_e) {}
    }
    if (info.passField) {
      tryConsumeStep2Password();
    }
  }

  // Subframe fokusring for fjernkontroll (f.eks. Apple ID idmsa.apple.com iframe på tv.apple.com)
  function collectSubframeControls() {
    return Array.from(
      document.querySelectorAll("input, button, a[href], select, [role='button'], [tabindex]:not([tabindex='-1'])")
    ).filter(isVisibleInputOrBtn);
  }

  function highlightSubframeControl(el) {
    if (subFocusedEl && subFocusedEl !== el) {
      try {
        subFocusedEl.style.outline = "";
        subFocusedEl.style.outlineOffset = "";
      } catch (_e) {}
    }
    subFocusedEl = el;
    if (!el) return;
    try {
      el.style.outline = "3px solid #f59e0b";
      el.style.outlineOffset = "3px";
      el.focus({ preventScroll: false });
    } catch (_e) {}
  }

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (!msg || typeof msg !== "object") return false;

    if (msg.type === "perform_frame_login") {
      const info = inspectAuthFields();
      const mode = String(msg.mode || "credentials");

      if (mode === "passkey") {
        const pkBtn = findPasskeyOrCodeButton();
        if (pkBtn) {
          try {
            pkBtn.click();
          } catch (_e) {}
          sendResponse({ handled: true, stage: "passkey" });
          return false;
        }
        return false;
      }

      if ((mode === "otp" || msg.otp) && info.otpFields.length > 0) {
        const codeStr = String(msg.otp || "").trim();
        if (!codeStr) {
          return false;
        }
        (async () => {
          if (info.otpFields.length > 1 && Number(info.otpFields[0].getAttribute("maxlength") || 0) === 1) {
            for (let i = 0; i < Math.min(info.otpFields.length, codeStr.length); i += 1) {
              await fillFieldWithTrustedCdp(info.otpFields[i], codeStr[i], false);
            }
            triggerSubmit(info.otpFields[info.otpFields.length - 1]);
          } else {
            await fillFieldWithTrustedCdp(info.otpFields[0], codeStr, true);
          }
          sendResponse({ handled: true, stage: "otp" });
        })();
        return true;
      }

      if (!info.userField && !info.passField) {
        return false;
      }

      (async () => {
        const u = String(msg.username || "");
        const p = String(msg.password || "");
        if (info.userField && info.passField) {
          if (u) await fillFieldWithTrustedCdp(info.userField, u, false);
          if (p) await fillFieldWithTrustedCdp(info.passField, p, true);
          else if (u) triggerSubmit(info.userField);
          sendResponse({ handled: true, stage: "both" });
          return;
        }
        if (info.userField && !info.passField) {
          if (p) {
            chrome.runtime.sendMessage(
              { type: "auth_store_step2_password", password: p },
              () => void chrome.runtime.lastError
            );
          }
          if (u) {
            await fillFieldWithTrustedCdp(info.userField, u, true);
            if (p) {
              if (step2CheckTimer) clearInterval(step2CheckTimer);
              let ticks = 0;
              step2CheckTimer = setInterval(() => {
                ticks += 1;
                tryConsumeStep2Password();
                if (ticks >= 16) {
                  clearInterval(step2CheckTimer);
                  step2CheckTimer = null;
                }
              }, 450);
            }
            sendResponse({ handled: true, stage: "username_step1" });
            return;
          }
        }
        if (info.passField && p) {
          await fillFieldWithTrustedCdp(info.passField, p, true);
          sendResponse({ handled: true, stage: "password_only" });
          return;
        }
      })();
      return true;
    }

    if (IS_SUBFRAME && msg.type === "subframe_cec_key") {
      const controls = collectSubframeControls();
      if (controls.length === 0) {
        return false;
      }
      const k = msg.key;
      if (k === "down" || k === "right") {
        subFocusIdx = (subFocusIdx + 1) % controls.length;
        highlightSubframeControl(controls[subFocusIdx]);
        sendResponse({ handled: true });
        return false;
      }
      if (k === "up" || k === "left") {
        subFocusIdx = subFocusIdx <= 0 ? controls.length - 1 : subFocusIdx - 1;
        highlightSubframeControl(controls[subFocusIdx]);
        sendResponse({ handled: true });
        return false;
      }
      if (k === "select") {
        if (subFocusIdx < 0 || subFocusIdx >= controls.length) subFocusIdx = 0;
        const target = controls[subFocusIdx];
        highlightSubframeControl(target);
        const tag = (target.tagName || "").toLowerCase();
        const tp = (target.type || "").toLowerCase();
        if (tag === "input" && !["submit", "button", "checkbox", "radio"].includes(tp)) {
          sendResponse({ handled: true, openTopKeyboard: true });
          return false;
        }
        try {
          target.click();
        } catch (_e) {}
        sendResponse({ handled: true });
        return false;
      }
    }
    return false;
  });

  setTimeout(reportAuthStatusIfChanged, 550);
  setInterval(reportAuthStatusIfChanged, 1100);
})();

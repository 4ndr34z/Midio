/* Midio Enhetsinnlogging & Innloggingsramme-hjelper (kjører i alle rammer inkl. Apple ID idmsa.apple.com, Amazon EU og Disney SSO)
 * - Oppdager innloggings-, Passkey- og 2FA/engangskode-skjemaer både i hovedside og kryss-domene iframes
 * - Støtter 1-stegs, 2-stegs (E-post -> Fortsett -> Passord eller Passkey) og landingsside -> Innlogging med ekte CDP-aktivering
 * - Gir også TV-fjernkontrollen piltast-fokus inne i kryss-domene innloggings-iframes (f.eks. tv.apple.com -> idmsa.apple.com)
 */
(function () {
  "use strict";

  const IS_SUBFRAME = window.top !== window.self;
  let lastReportedStage = "";
  let subFocusIdx = -1;
  let subFocusedEl = null;
  let step2CheckTimer = null;
  let step2AutoBusy = false;

  // Videresend WebAuthn-modaltilstand fra ua_spoof.js (MAIN world) til background.js -> hostd (Wayland wtype-styring)
  window.addEventListener("message", (ev) => {
    if (ev.source !== window || !ev.data || typeof ev.data !== "object") return;
    if (typeof ev.data.__midio_webauthn_modal === "boolean") {
      try {
        chrome.runtime.sendMessage(
          {
            type: "webauthn_modal_state",
            active: Boolean(ev.data.__midio_webauthn_modal),
            ok: Boolean(ev.data.ok),
          },
          () => void chrome.runtime.lastError
        );
      } catch (_e) {}
    }
  });

  function getEffectiveVisualElement(el) {
    if (!el) return null;
    if (el.classList && el.classList.contains("a-button-input") && el.closest) {
      const wrap = el.closest(".a-button");
      if (wrap) return wrap;
    }
    return el;
  }

  function isVisibleInputOrBtn(el) {
    if (!el || el.disabled || el.getAttribute("aria-disabled") === "true") {
      return false;
    }
    const isAmazonBtnInput = Boolean(el.classList && el.classList.contains("a-button-input"));
    if (!isAmazonBtnInput && el.getAttribute("aria-hidden") === "true") {
      return false;
    }
    const tag = (el.tagName || "").toLowerCase();
    if (tag === "input" && (el.type || "").toLowerCase() === "hidden") return false;

    const visEl = getEffectiveVisualElement(el) || el;
    const r = visEl.getBoundingClientRect();
    if (r.width < 18 || r.height < 16) return false;
    const vw = window.innerWidth || 800;
    const vh = window.innerHeight || 600;
    if (r.bottom < 0 || r.top > vh + 80 || r.right < 0 || r.left > vw + 60) return false;
    const st = window.getComputedStyle(visEl);
    if (!st || st.display === "none" || st.visibility === "hidden" || parseFloat(st.opacity || "1") <= 0.05) {
      return false;
    }
    return true;
  }

  function getControlSearchText(el) {
    if (!el) return "";
    const parts = [
      el.id || "",
      el.name || "",
      el.getAttribute("data-testid") || "",
      el.getAttribute("data-uia") || "",
      el.getAttribute("data-automation-id") || "",
      el.textContent || "",
      el.value || "",
      el.getAttribute("aria-label") || "",
      el.getAttribute("title") || "",
    ];
    const labelledBy = (el.getAttribute("aria-labelledby") || "").trim();
    if (labelledBy) {
      const ids = labelledBy.split(/\s+/);
      for (let i = 0; i < ids.length; i += 1) {
        const refEl = ids[i] ? document.getElementById(ids[i]) : null;
        if (refEl && refEl.textContent) {
          parts.push(refEl.textContent);
        }
      }
    }
    if (el.closest) {
      const aBtn = el.closest(".a-button");
      if (aBtn && aBtn.textContent) {
        parts.push(aBtn.textContent);
      }
    }
    return parts.join(" ").replace(/\s+/g, " ").trim().toLowerCase();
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

    const passkeyBtn = findPasskeyOrCodeButton();
    let stage = "";
    if (otpFields.length > 0) stage = "otp";
    else if (userField && passField) stage = "both";
    else if (passField) stage = "password";
    else if (userField && (isLikelyAuthUrl() || findAuthSubmitButton())) stage = "username";
    else if (passkeyBtn && isLikelyAuthUrl()) stage = "passkey";

    return { stage, userField, passField, otpFields, passkeyBtn };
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
      p.includes("/ap/cvf") ||
      p.includes("/ap/mfa") ||
      p.includes("/login") ||
      p.includes("/logginn") ||
      p.includes("/auth") ||
      p.includes("/identity")
    );
  }

  function findAuthSubmitButton() {
    const selectors = [
      "input#signInSubmit",
      "#signInSubmit",
      "input#continue",
      "#continue input.a-button-input",
      "#continue",
      "button#sign-in",
      "#sign-in",
      "button[type='submit']",
      "input[type='submit']:not([id*='passkey'])",
      "[data-uia*='login-submit']",
      "[data-uia*='submit']",
      "[data-testid*='submit']",
      "[data-testid*='continue']",
      "[data-testid*='login']",
    ];
    for (let i = 0; i < selectors.length; i += 1) {
      const el = document.querySelector(selectors[i]);
      if (!el || !isVisibleInputOrBtn(el)) continue;
      const stxt = getControlSearchText(el);
      if (stxt.includes("passkey") || stxt.includes("passnøkkel") || stxt.includes("create your amazon account")) {
        continue;
      }
      return el;
    }
    const buttons = Array.from(
      document.querySelectorAll("button, [role='button'], input[type='button'], input[type='submit'], input.a-button-input")
    );
    for (let i = 0; i < buttons.length; i += 1) {
      const b = buttons[i];
      if (!isVisibleInputOrBtn(b)) continue;
      const txt = ((b.textContent || "") + " " + (b.value || "") + " " + (b.getAttribute("aria-label") || "")).trim().toLowerCase();
      const fullTxt = txt || getControlSearchText(b);
      if (fullTxt.includes("passkey") || fullTxt.includes("passnøkkel")) continue;
      if (
        txt === "fortsett" ||
        txt === "continue" ||
        txt === "logg inn" ||
        txt === "logg på" ||
        txt === "sign in" ||
        txt === "neste" ||
        txt === "next" ||
        txt === "bekreft" ||
        txt === "verify" ||
        fullTxt.endsWith(" continue") ||
        fullTxt.endsWith(" fortsett")
      ) {
        return b;
      }
    }
    return null;
  }

  function findPasskeyOrCodeButton() {
    const directSelectors = [
      "input#auth-signin-via-passkey-btn",
      "#auth-signin-via-passkey-btn input.a-button-input",
      "#auth-signin-via-passkey-btn",
      "button[id*='passkey' i]",
      "input[id*='passkey' i]",
      "[data-testid*='passkey' i]",
      "[data-uia*='passkey' i]",
      "[data-automation-id*='passkey' i]",
    ];
    for (let i = 0; i < directSelectors.length; i += 1) {
      const el = document.querySelector(directSelectors[i]);
      if (el && isVisibleInputOrBtn(el)) return el;
    }

    const nodes = Array.from(
      document.querySelectorAll(
        "button, a[href], [role='button'], input[type='button'], input[type='submit'], input.a-button-input"
      )
    );
    // Prioriter ekte Passkey-knapper først, deretter innloggingskode / Vipps
    let fallbackCodeBtn = null;
    for (let i = 0; i < nodes.length; i += 1) {
      const b = nodes[i];
      if (!isVisibleInputOrBtn(b)) continue;
      const txt = getControlSearchText(b);
      if (txt.includes("passkey") || txt.includes("passnøkkel")) {
        return b;
      }
      if (
        !fallbackCodeBtn &&
        (txt.includes("sign-in code") ||
          txt.includes("innloggingskode") ||
          txt.includes("bruk en kode") ||
          txt.includes("vipps") ||
          txt.includes("qr-kode") ||
          txt.includes("qr code"))
      ) {
        fallbackCodeBtn = b;
      }
    }
    return fallbackCodeBtn;
  }

  function findLandingSignInAction() {
    if (IS_SUBFRAME || isLikelyAuthUrl()) return null;
    // Ikke klikk bakgrunnens «Logg på»-knapp på nytt dersom en kryss-domene innloggings-iframe (f.eks. idmsa.apple.com) allerede er åpen
    const openAuthIframe = document.querySelector(
      "iframe[src*='apple.com'], iframe[id*='aid-auth'], [aria-modal='true'] iframe, [role='dialog'] iframe"
    );
    if (openAuthIframe) {
      const ifrRect = openAuthIframe.getBoundingClientRect();
      if (ifrRect.width >= 120 && ifrRect.height >= 100) return null;
    }
    const candidates = Array.from(
      document.querySelectorAll(
        "button, a[href], [role='button'], [data-testid*='sign-in' i], [data-testid*='signin' i], [data-uia*=' login' i]"
      )
    );
    for (let i = 0; i < candidates.length; i += 1) {
      const el = candidates[i];
      if (!isVisibleInputOrBtn(el)) continue;
      const label = ((el.textContent || "") + " " + (el.getAttribute("aria-label") || "")).replace(/\s+/g, " ").trim().toLowerCase();
      if (
        label === "logg på" ||
        label === "logg inn" ||
        label === "sign in" ||
        label === "log in" ||
        label === "logg på apple tv" ||
        label === "sign in to prime"
      ) {
        return { kind: "element", el };
      }
    }
    // Prime Video skjuler ofte selve «Sign In»-lenken inne i profilmenyen øverst til høyre før muse-hover:
    const hiddenSignInLink = document.querySelector(
      "a[href*='/auth-redirect'], a[href*='/ap/signin'], a[data-automation-id*='signin' i][href]"
    );
    if (hiddenSignInLink && hiddenSignInLink.href && /^https?:\/\//i.test(hiddenSignInLink.href)) {
      return { kind: "url", url: hiddenSignInLink.href };
    }
    return null;
  }

  function activateControlWithTrustedCdp(el) {
    if (!el) return Promise.resolve(false);
    const visEl = getEffectiveVisualElement(el) || el;
    try {
      visEl.scrollIntoView({ block: "center", inline: "center" });
    } catch (_e) {}
    try {
      el.focus({ preventScroll: true });
    } catch (_e2) {}

    return new Promise((resolve) => {
      setTimeout(() => {
        const r = visEl.getBoundingClientRect();
        const cx = Math.round(r.left + r.width * 0.5);
        const cy = Math.round(r.top + r.height * 0.5);
        try {
          chrome.runtime.sendMessage(
            {
              type: "auth_cdp_activate_control",
              isSubframe: IS_SUBFRAME,
              cx,
              cy,
              host: window.location.hostname || "",
            },
            (resp) => {
              void chrome.runtime.lastError;
              if (resp && resp.ok) {
                resolve(true);
              } else {
                try {
                  el.click();
                } catch (_e3) {}
                resolve(true);
              }
            }
          );
        } catch (_err) {
          try {
            el.click();
          } catch (_e4) {}
          resolve(true);
        }
      }, 55);
    });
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
        activateControlWithTrustedCdp(btn);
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
      await new Promise((r) => setTimeout(r, 95));
      await activateControlWithTrustedCdp(clickedBtn);
    } else if (shouldSubmit) {
      triggerSubmit(el);
    }
    return true;
  }

  function schedulePendingFollowupPolls() {
    if (step2CheckTimer) clearInterval(step2CheckTimer);
    let ticks = 0;
    step2CheckTimer = setInterval(() => {
      ticks += 1;
      tryAdvancePendingMultiStepAuth();
      if (ticks >= 24) {
        clearInterval(step2CheckTimer);
        step2CheckTimer = null;
      }
    }, 420);
  }

  async function tryAdvancePendingMultiStepAuth() {
    if (step2AutoBusy) return;
    const info = inspectAuthFields();

    // 1. Sjekk om brukeren venter på 2-stegs Passkey (f.eks. Prime Video Steg 1 E-post -> Steg 2 «Sign in with a passkey»,
    //    eller Apple TV+ «Logg på» -> idmsa.apple.com iframe -> «Logg på med passnøkkel»)
    if (info.passkeyBtn || info.userField) {
      chrome.runtime.sendMessage({ type: "auth_peek_step2_passkey" }, async (pkState) => {
        void chrome.runtime.lastError;
        if (!pkState || !pkState.ok || step2AutoBusy) return;

        if (info.passkeyBtn) {
          step2AutoBusy = true;
          chrome.runtime.sendMessage({ type: "auth_consume_step2_passkey" }, async (consumed) => {
            void chrome.runtime.lastError;
            try {
              if (consumed && consumed.ok) {
                if (info.userField && consumed.username && !String(info.userField.value || "").trim()) {
                  await fillFieldWithTrustedCdp(info.userField, consumed.username, false);
                }
                await activateControlWithTrustedCdp(info.passkeyBtn);
              }
            } finally {
              setTimeout(() => {
                step2AutoBusy = false;
              }, 900);
            }
          });
          return;
        }

        if (info.userField && pkState.username) {
          step2AutoBusy = true;
          chrome.runtime.sendMessage({ type: "auth_consume_step1_passkey_username" }, async (uResp) => {
            void chrome.runtime.lastError;
            try {
              if (uResp && uResp.ok && uResp.username) {
                await fillFieldWithTrustedCdp(info.userField, uResp.username, true);
                schedulePendingFollowupPolls();
              }
            } finally {
              setTimeout(() => {
                step2AutoBusy = false;
              }, 900);
            }
          });
        }
      });
    }

    // 2. Sjekk om brukeren venter på 2-stegs brukernavn/passord
    if (info.passField || info.userField) {
      chrome.runtime.sendMessage({ type: "auth_peek_step2_credentials" }, async (credSt) => {
        void chrome.runtime.lastError;
        if (!credSt || !credSt.ok || step2AutoBusy) return;

        if (info.passField && credSt.hasPassword) {
          step2AutoBusy = true;
          chrome.runtime.sendMessage({ type: "auth_consume_step2_password" }, async (resp) => {
            void chrome.runtime.lastError;
            try {
              if (resp && resp.ok && resp.password) {
                if (info.userField && resp.username && !String(info.userField.value || "").trim()) {
                  await fillFieldWithTrustedCdp(info.userField, resp.username, false);
                }
                await fillFieldWithTrustedCdp(info.passField, resp.password, true);
              }
            } finally {
              setTimeout(() => {
                step2AutoBusy = false;
              }, 900);
            }
          });
          return;
        }

        if (info.userField && !info.passField && credSt.hasUsername) {
          step2AutoBusy = true;
          chrome.runtime.sendMessage({ type: "auth_consume_step1_username" }, async (uResp) => {
            void chrome.runtime.lastError;
            try {
              if (uResp && uResp.ok && uResp.username) {
                await fillFieldWithTrustedCdp(info.userField, uResp.username, true);
                schedulePendingFollowupPolls();
              }
            } finally {
              setTimeout(() => {
                step2AutoBusy = false;
              }, 900);
            }
          });
        }
      });
    }
  }

  const FAST_AUTH_PROBE_SELECTOR = [
    "input[type='password']",
    "input[type='email']",
    "input[type='tel']",
    "input[autocomplete*='one-time']",
    "input[autocomplete*='username']",
    "input[name*='email' i]",
    "input[name*='user' i]",
    "input[id*='email' i]",
    "input[id*='passkey' i]",
    "button[id*='passkey' i]",
    "[data-testid*='passkey' i]",
    "[data-uia*='login']",
  ].join(",");

  function reportAuthStatusIfChanged() {
    // 0-CPU hurtigutgang når vi verken er på en innloggings-URL eller har innloggingsfelter i DOM (f.eks. under filmvisning)
    if (!lastReportedStage && !step2CheckTimer && !isLikelyAuthUrl() && !document.querySelector(FAST_AUTH_PROBE_SELECTOR)) {
      return;
    }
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
    if (info.stage) {
      tryAdvancePendingMultiStepAuth();
    }
  }

  // Subframe fokusring for fjernkontroll (f.eks. Apple ID idmsa.apple.com iframe på tv.apple.com)
  function collectSubframeControls() {
    return Array.from(
      document.querySelectorAll(
        "input, button, a[href], select, [role='button'], input.a-button-input, [tabindex]:not([tabindex='-1'])"
      )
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
      const u = String(msg.username || "").trim();
      const p = String(msg.password || "");

      if (mode === "passkey") {
        const pkBtn = info.passkeyBtn || findPasskeyOrCodeButton();
        if (pkBtn) {
          (async () => {
            if (info.userField && u && String(info.userField.value || "").trim() !== u) {
              await fillFieldWithTrustedCdp(info.userField, u, false);
            }
            await activateControlWithTrustedCdp(pkBtn);
            sendResponse({ handled: true, stage: "passkey_triggered" });
          })();
          return true;
        }

        // 2-stegs Passkey (f.eks. Amazon Prime Video Steg 1 der kun #ap_email + Fortsett vises før Passkey-knappen på Steg 2!)
        if (info.userField) {
          const existingVal = String(info.userField.value || "").trim();
          const effUser = u || existingVal;
          if (!effUser) {
            try {
              info.userField.focus({ preventScroll: false });
            } catch (_e) {}
            sendResponse({ handled: true, stage: "need_username" });
            return false;
          }
          (async () => {
            chrome.runtime.sendMessage(
              { type: "auth_store_step2_passkey", username: "" },
              () => void chrome.runtime.lastError
            );
            if (u && u !== existingVal) {
              await fillFieldWithTrustedCdp(info.userField, u, true);
            } else {
              const sb = findAuthSubmitButton();
              if (sb) await activateControlWithTrustedCdp(sb);
              else triggerSubmit(info.userField);
            }
            schedulePendingFollowupPolls();
            sendResponse({ handled: true, stage: "passkey_step1_submitted" });
          })();
          return true;
        }

        // Hvis brukeren står på landingssiden (f.eks. primevideo.com eller tv.apple.com/no) før «Logg på» er trykket:
        const landingAct = findLandingSignInAction();
        if (landingAct) {
          (async () => {
            chrome.runtime.sendMessage(
              { type: "auth_store_step2_passkey", username: u },
              () => void chrome.runtime.lastError
            );
            if (landingAct.kind === "url" && landingAct.url) {
              window.location.assign(landingAct.url);
            } else if (landingAct.el) {
              await activateControlWithTrustedCdp(landingAct.el);
            }
            schedulePendingFollowupPolls();
            sendResponse({ handled: true, stage: "passkey_opening_signin" });
          })();
          return true;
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
        const landingAct = (u || p) ? findLandingSignInAction() : null;
        if (landingAct) {
          (async () => {
            chrome.runtime.sendMessage(
              { type: "auth_store_step2_password", username: u, password: p },
              () => void chrome.runtime.lastError
            );
            if (landingAct.kind === "url" && landingAct.url) {
              window.location.assign(landingAct.url);
            } else if (landingAct.el) {
              await activateControlWithTrustedCdp(landingAct.el);
            }
            schedulePendingFollowupPolls();
            sendResponse({ handled: true, stage: "opening_signin" });
          })();
          return true;
        }
        return false;
      }

      (async () => {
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
              { type: "auth_store_step2_password", username: "", password: p },
              () => void chrome.runtime.lastError
            );
          }
          if (u) {
            await fillFieldWithTrustedCdp(info.userField, u, true);
            if (p) {
              schedulePendingFollowupPolls();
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
        sendResponse({ handled: false });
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
        activateControlWithTrustedCdp(target);
        sendResponse({ handled: true });
        return false;
      }
    }
    return false;
  });

  setTimeout(reportAuthStatusIfChanged, 450);
  setInterval(reportAuthStatusIfChanged, 950);
})();

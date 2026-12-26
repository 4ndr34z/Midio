/* Midio TV Kiosk Background Service Worker (Manifest V3)
 * - Lytter på http://127.0.0.1/api/player/tv/remote-stream for både HDMI-CEC-taster og nettbrett-kommandoer
 * - Styrer NRK TV, Netflix, Prime Video og Disney+ med ekte hardware-trusted Chrome Debugger Input (isTrusted = true)
 */
"use strict";

const MIDIO_HOME_URL = "http://127.0.0.1/?tv_kiosk=1#tv_home=1";
const REMOTE_STREAM_URL = "http://127.0.0.1/api/player/tv/remote-stream";
const STREAMING_STATE_URL = "http://127.0.0.1/api/player/tv/streaming-state";
const STREAMING_CONTROL_URL = "http://127.0.0.1/api/player/tv/streaming";

let cachedCsrfToken = "";
let cachedTvKioskToken = "";

async function fetchStreamingMediaState() {
  try {
    const resp = await fetch(STREAMING_STATE_URL, {
      method: "GET",
      credentials: "include",
      cache: "no-store",
    });
    if (!resp.ok) return { ok: false };
    const data = await resp.json();
    if (data && typeof data.csrf_token === "string" && data.csrf_token) {
      cachedCsrfToken = data.csrf_token;
    }
    if (data && typeof data.tv_kiosk_token === "string" && data.tv_kiosk_token) {
      cachedTvKioskToken = data.tv_kiosk_token;
    }
    return data || { ok: false };
  } catch (_err) {
    return { ok: false };
  }
}

async function sendStreamingMediaAction(payload) {
  if (!cachedTvKioskToken && !cachedCsrfToken) {
    await fetchStreamingMediaState();
  }
  const doPost = async () => {
    const headers = {
      "Content-Type": "application/json",
    };
    if (cachedCsrfToken) headers["X-CSRF-Token"] = cachedCsrfToken;
    if (cachedTvKioskToken) headers["X-Midio-TV-Kiosk-Token"] = cachedTvKioskToken;
    return fetch(STREAMING_CONTROL_URL, {
      method: "POST",
      credentials: "include",
      headers,
      body: JSON.stringify({ action: "media", ...(payload || {}) }),
    });
  };

  try {
    let resp = await doPost();
    if (resp.status === 401 || resp.status === 403) {
      await fetchStreamingMediaState();
      resp = await doPost();
    }
    const data = await resp.json();
    return data || { ok: false };
  } catch (_err) {
    return { ok: false };
  }
}

const STREAMING_PERMISSION_PATTERNS = [
  "https://*.nrk.no/*",
  "https://*.netflix.com/*",
  "https://*.primevideo.com/*",
  "https://*.amazon.com/*",
  "https://*.amazon.co.uk/*",
  "https://*.amazon.de/*",
  "https://*.amazon.se/*",
  "https://*.amazon.fr/*",
  "https://*.amazon.es/*",
  "https://*.amazon.it/*",
  "https://*.amazon.nl/*",
  "https://*.disneyplus.com/*",
  "https://*.disney.com/*",
  "https://*.bamgrid.com/*",
  "https://*.dssott.com/*",
  "https://*.apple.com/*",
  "https://*.cdn-apple.com/*",
  "https://*.mzstatic.com/*",
  "https://*.applemusic.com/*",
  "https://*.icloud.com/*",
  "http://127.0.0.1/*",
  "http://localhost/*",
];

function autoAllowStreamingContentSettings() {
  if (!chrome.contentSettings) return;
  const settingApis = [
    "notifications",
    "location",
    "popups",
    "cookies",
    "javascript",
    "images",
    "automaticDownloads",
    "unsandboxedPlugins",
  ];
  for (const pattern of STREAMING_PERMISSION_PATTERNS) {
    for (const apiName of settingApis) {
      const api = chrome.contentSettings[apiName];
      if (api && typeof api.set === "function") {
        try {
          api.set({ primaryPattern: pattern, setting: "allow" }, () => {
            void chrome.runtime.lastError;
          });
        } catch (_e) {}
      }
    }
  }
}

autoAllowStreamingContentSettings();
if (chrome.runtime && chrome.runtime.onInstalled) {
  chrome.runtime.onInstalled.addListener(() => autoAllowStreamingContentSettings());
}
if (chrome.runtime && chrome.runtime.onStartup) {
  chrome.runtime.onStartup.addListener(() => autoAllowStreamingContentSettings());
}

let eventSource = null;
let reconnectTimer = null;
let remoteSeq = 0;
let attachedTabId = null;

// Kortlivet (maks 25 s) steg-2 passord kun i RAM for 2-trinns innlogging (Amazon / Apple ID / Disney+ / NRK)
let pendingStep2Auth = { tabId: null, password: "", expiresAt: 0 };
let activeSubframeAuthTabId = null;

async function claimDeviceLoginTicket(ticket) {
  if (!ticket) return null;
  if (!cachedTvKioskToken && !cachedCsrfToken) {
    await fetchStreamingMediaState();
  }
  const doClaim = async () => {
    const headers = { "Content-Type": "application/json" };
    if (cachedCsrfToken) headers["X-CSRF-Token"] = cachedCsrfToken;
    if (cachedTvKioskToken) headers["X-Midio-TV-Kiosk-Token"] = cachedTvKioskToken;
    return fetch(STREAMING_CONTROL_URL, {
      method: "POST",
      credentials: "include",
      headers,
      body: JSON.stringify({ action: "claim_device_login", ticket }),
    });
  };
  try {
    let resp = await doClaim();
    if (resp.status === 401 || resp.status === 403) {
      await fetchStreamingMediaState();
      resp = await doClaim();
    }
    if (!resp.ok) return null;
    const data = await resp.json();
    return data && data.ok ? data : null;
  } catch (_e) {
    return null;
  }
}

// Virtuell peker-posisjon på 1920x1080 TV-flate
let pointerX = 960;
let pointerY = 520;
let navMode = "spatial"; // "spatial" (TV-fokus kort-til-kort) | "pointer" (fri peker)
let pointerParked = false;
let lastMoveTs = 0;
let stepAccel = 0;

function isLocalMidioUrl(url) {
  if (!url) return true;
  return (
    url.startsWith("http://127.0.0.1") ||
    url.startsWith("https://127.0.0.1") ||
    url.startsWith("http://localhost") ||
    url.startsWith("chrome://") ||
    url.startsWith("about:")
  );
}

async function getPrimaryTab() {
  const tabs = await chrome.tabs.query({ active: true });
  if (tabs && tabs.length > 0) return tabs[0];
  const all = await chrome.tabs.query({});
  return all && all.length > 0 ? all[0] : null;
}

async function ensureDebugger(tabId) {
  if (!tabId) return false;
  if (attachedTabId === tabId) return true;
  if (attachedTabId && attachedTabId !== tabId) {
    try {
      await chrome.debugger.detach({ tabId: attachedTabId });
    } catch (_e) {}
    attachedTabId = null;
  }
  try {
    await chrome.debugger.attach({ tabId }, "1.3");
    attachedTabId = tabId;
    return true;
  } catch (err) {
    const msg = String(err && err.message ? err.message : err);
    if (msg.includes("Already attached")) {
      attachedTabId = tabId;
      return true;
    }
    return false;
  }
}

chrome.debugger.onDetach.addListener((source) => {
  if (source && source.tabId === attachedTabId) {
    attachedTabId = null;
  }
});

async function sendCdp(tabId, method, params) {
  const ok = await ensureDebugger(tabId);
  if (!ok) return null;
  try {
    return await chrome.debugger.sendCommand({ tabId }, method, params || {});
  } catch (_e) {
    attachedTabId = null;
    const retry = await ensureDebugger(tabId);
    if (!retry) return null;
    try {
      return await chrome.debugger.sendCommand({ tabId }, method, params || {});
    } catch (_e2) {
      return null;
    }
  }
}

function sendHudMessage(tabId, payload) {
  if (!tabId) return Promise.resolve(null);
  return new Promise((resolve) => {
    try {
      chrome.tabs.sendMessage(tabId, payload, (resp) => {
        void chrome.runtime.lastError;
        resolve(resp || null);
      });
    } catch (_e) {
      resolve(null);
    }
  });
}

async function navigateToUrl(targetUrl) {
  const tab = await getPrimaryTab();
  if (!tab || !tab.id) return;
  if (isLocalMidioUrl(targetUrl) && attachedTabId === tab.id) {
    try {
      await chrome.debugger.detach({ tabId: tab.id });
    } catch (_e) {}
    attachedTabId = null;
  }
  pointerX = 960;
  pointerY = 520;
  navMode = "spatial";
  await chrome.tabs.update(tab.id, { url: targetUrl });
}

const KEY_DEFS = {
  Enter: { key: "Enter", code: "Enter", windowsVirtualKeyCode: 13 },
  Escape: { key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 },
  Space: { key: " ", code: "Space", windowsVirtualKeyCode: 32, text: " " },
  Backspace: { key: "Backspace", code: "Backspace", windowsVirtualKeyCode: 8 },
  Tab: { key: "Tab", code: "Tab", windowsVirtualKeyCode: 9 },
  ArrowUp: { key: "ArrowUp", code: "ArrowUp", windowsVirtualKeyCode: 38 },
  ArrowDown: { key: "ArrowDown", code: "ArrowDown", windowsVirtualKeyCode: 40 },
  ArrowLeft: { key: "ArrowLeft", code: "ArrowLeft", windowsVirtualKeyCode: 37 },
  ArrowRight: { key: "ArrowRight", code: "ArrowRight", windowsVirtualKeyCode: 39 },
  KeyF: { key: "f", code: "KeyF", windowsVirtualKeyCode: 70, text: "f" },
  KeyM: { key: "m", code: "KeyM", windowsVirtualKeyCode: 77, text: "m" },
};

async function dispatchTrustedKey(tabId, keyName) {
  const def = KEY_DEFS[keyName];
  if (!def) return;
  await sendCdp(tabId, "Input.dispatchKeyEvent", {
    type: def.text ? "rawKeyDown" : "keyDown",
    key: def.key,
    code: def.code,
    windowsVirtualKeyCode: def.windowsVirtualKeyCode,
    nativeVirtualKeyCode: def.windowsVirtualKeyCode,
  });
  if (def.text) {
    await sendCdp(tabId, "Input.dispatchKeyEvent", {
      type: "char",
      key: def.key,
      code: def.code,
      text: def.text,
      unmodifiedText: def.text,
      windowsVirtualKeyCode: def.windowsVirtualKeyCode,
    });
  }
  await sendCdp(tabId, "Input.dispatchKeyEvent", {
    type: "keyUp",
    key: def.key,
    code: def.code,
    windowsVirtualKeyCode: def.windowsVirtualKeyCode,
    nativeVirtualKeyCode: def.windowsVirtualKeyCode,
  });
}

async function movePointerBy(tabId, dx, dy) {
  const hudInfo = await sendHudMessage(tabId, { type: "get_viewport" });
  const vw = (hudInfo && hudInfo.vw) || 1920;
  const vh = (hudInfo && hudInfo.vh) || 1080;

  let nextX = pointerX + dx;
  let nextY = pointerY + dy;
  let scrollDy = 0;
  if (nextY < 56 && dy < 0) {
    scrollDy = -260;
    nextY = 56;
  } else if (nextY > vh - 56 && dy > 0) {
    scrollDy = 260;
    nextY = vh - 56;
  }
  pointerX = Math.max(16, Math.min(vw - 16, Math.round(nextX)));
  pointerY = Math.max(16, Math.min(vh - 16, Math.round(nextY)));

  await sendCdp(tabId, "Input.dispatchMouseEvent", {
    type: "mouseMoved",
    x: pointerX,
    y: pointerY,
    button: "none",
  });
  if (scrollDy !== 0) {
    await sendCdp(tabId, "Input.dispatchMouseEvent", {
      type: "mouseWheel",
      x: pointerX,
      y: pointerY,
      deltaX: 0,
      deltaY: scrollDy,
    });
  }
  await sendHudMessage(tabId, {
    type: "pointer_update",
    x: pointerX,
    y: pointerY,
    mode: navMode,
  });
}

async function parkPointerAway(tabId) {
  if (pointerParked) return;
  pointerParked = true;
  await sendCdp(tabId, "Input.dispatchMouseEvent", {
    type: "mouseMoved",
    x: 2,
    y: 2,
    button: "none",
  });
}

async function hoverAtCoords(tabId, x, y) {
  pointerParked = false;
  pointerX = Math.max(8, Math.round(Number(x) || pointerX));
  pointerY = Math.max(8, Math.round(Number(y) || pointerY));
  await sendCdp(tabId, "Input.dispatchMouseEvent", {
    type: "mouseMoved",
    x: pointerX,
    y: pointerY,
    button: "none",
  });
}

async function clickAtCoords(tabId, x, y, showReticle) {
  pointerParked = false;
  const cx = typeof x === "number" ? Math.max(8, Math.round(x)) : pointerX;
  const cy = typeof y === "number" ? Math.max(8, Math.round(y)) : pointerY;
  if (showReticle) {
    pointerX = cx;
    pointerY = cy;
  }
  await sendCdp(tabId, "Input.dispatchMouseEvent", {
    type: "mouseMoved",
    x: cx,
    y: cy,
    button: "none",
  });
  await sendCdp(tabId, "Input.dispatchMouseEvent", {
    type: "mousePressed",
    x: cx,
    y: cy,
    button: "left",
    buttons: 1,
    clickCount: 1,
  });
  await sendCdp(tabId, "Input.dispatchMouseEvent", {
    type: "mouseReleased",
    x: cx,
    y: cy,
    button: "left",
    buttons: 0,
    clickCount: 1,
  });
  await sendHudMessage(tabId, {
    type: "pointer_clicked",
    x: cx,
    y: cy,
    showReticle: Boolean(showReticle),
  });
}

async function clickAtPointer(tabId) {
  await clickAtCoords(tabId, pointerX, pointerY, true);
}

async function handleStreamingCecKey(tab, key) {
  const tabId = tab.id;
  if (key === "f_red") {
    await navigateToUrl(MIDIO_HOME_URL);
    return;
  }

  // I TV-Fokus: parker alltid pekeren i hjørnet (2,2) så snart brukeren blar med piltastene
  if (navMode === "spatial" && (key === "up" || key === "down" || key === "left" || key === "right")) {
    await parkPointerAway(tabId);
  }

  // Gi HUD (TV-Fokus, skjermtastatur og tjenestevelger) førsterett hvis en modal/meny er åpen,
  // men la ev. aktiv innloggings-iframe (f.eks. Apple ID idmsa.apple.com på tv.apple.com) få piltaster når HUD er lukket!
  if (
    activeSubframeAuthTabId === tabId &&
    (key === "up" || key === "down" || key === "left" || key === "right" || key === "select")
  ) {
    const hudOverlayCheck = await sendHudMessage(tabId, { type: "get_overlay_state" });
    if (!hudOverlayCheck || hudOverlayCheck.overlayState === "none") {
      const subRes = await sendHudMessage(tabId, { type: "subframe_cec_key", key });
      if (subRes && subRes.handled) {
        if (subRes.openTopKeyboard) {
          await sendHudMessage(tabId, { type: "open_device_login_overlay" });
        }
        return;
      }
    }
  }

  // Gi HUD (TV-Fokus, skjermtastatur og tjenestevelger) førsterett
  const hudRes = await sendHudMessage(tabId, { type: "cec_key", key, mode: navMode });
  if (hudRes && hudRes.handled) {
    if (hudRes.action === "hover_at") {
      await hoverAtCoords(tabId, hudRes.x, hudRes.y);
    } else if (hudRes.action === "click_at") {
      await clickAtCoords(tabId, hudRes.x, hudRes.y, false);
    } else if (hudRes.action === "wake_player_controls") {
      const wx = Math.round(Number(hudRes.x) || 960);
      const wy = Math.round(Number(hudRes.y) || 880);
      await hoverAtCoords(tabId, Math.max(40, wx - 36), wy);
      await hoverAtCoords(tabId, wx, wy);
      setTimeout(() => {
        sendHudMessage(tabId, { type: "focus_player_controls" }).then((follow) => {
          if (follow && follow.action === "hover_at") {
            hoverAtCoords(tabId, follow.x, follow.y);
          }
        });
      }, 115);
    } else if (hudRes.action === "trusted_key" && hudRes.key) {
      await dispatchTrustedKey(tabId, String(hudRes.key));
    } else if (hudRes.action === "insert_text" && typeof hudRes.text === "string") {
      await sendCdp(tabId, "Input.insertText", { text: hudRes.text });
    } else if (hudRes.action === "backspace") {
      await dispatchTrustedKey(tabId, "Backspace");
    } else if (hudRes.action === "enter") {
      await dispatchTrustedKey(tabId, "Enter");
    } else if (hudRes.action === "navigate" && hudRes.url) {
      await navigateToUrl(hudRes.url);
    } else if (hudRes.action === "go_home") {
      await navigateToUrl(MIDIO_HOME_URL);
    } else if (hudRes.action === "go_back") {
      try {
        await chrome.tabs.goBack(tabId);
      } catch (_e) {
        await navigateToUrl(MIDIO_HOME_URL);
      }
    } else if (hudRes.action === "set_mode" && hudRes.mode) {
      navMode = hudRes.mode;
    }
    return;
  }

  if (key === "play_pause" || key === "play" || key === "pause") {
    await dispatchTrustedKey(tabId, "Space");
    return;
  }
  if (key === "forward" || key === "next") {
    await dispatchTrustedKey(tabId, "ArrowRight");
    return;
  }
  if (key === "rewind" || key === "prev") {
    await dispatchTrustedKey(tabId, "ArrowLeft");
    return;
  }

  if (key === "up" || key === "down" || key === "left" || key === "right") {
    if (navMode === "arrows") {
      const map = { up: "ArrowUp", down: "ArrowDown", left: "ArrowLeft", right: "ArrowRight" };
      await dispatchTrustedKey(tabId, map[key]);
      return;
    }
    const now = Date.now();
    if (now - lastMoveTs < 280) {
      stepAccel = Math.min(5, stepAccel + 1);
    } else {
      stepAccel = 0;
    }
    lastMoveTs = now;
    const step = 44 + stepAccel * 20;
    const dx = key === "left" ? -step : key === "right" ? step : 0;
    const dy = key === "up" ? -step : key === "down" ? step : 0;
    await movePointerBy(tabId, dx, dy);
    return;
  }

  if (key === "select") {
    if (navMode === "arrows") {
      await dispatchTrustedKey(tabId, "Enter");
    } else {
      await clickAtPointer(tabId);
    }
    return;
  }

  if (key === "back") {
    if (hudRes && hudRes.isFullscreen) {
      await dispatchTrustedKey(tabId, "Escape");
      return;
    }
    try {
      await chrome.tabs.goBack(tabId);
    } catch (_e) {
      await navigateToUrl(MIDIO_HOME_URL);
    }
  }
}

async function handleBrowserCommand(action, payload) {
  const data = payload || {};
  if (action === "navigate" && data.url) {
    await navigateToUrl(String(data.url));
    return;
  }
  if (action === "home") {
    await navigateToUrl(MIDIO_HOME_URL);
    return;
  }
  const tab = await getPrimaryTab();
  if (!tab || !tab.id || isLocalMidioUrl(tab.url || "")) return;
  const tabId = tab.id;

  if (action === "device_login_ready" && data.ticket) {
    const claimed = await claimDeviceLoginTicket(String(data.ticket));
    if (!claimed) return;
    await sendHudMessage(tabId, { type: "device_login_applied" });
    const frameRes = await sendHudMessage(tabId, {
      type: "perform_frame_login",
      mode: claimed.mode || "credentials",
      username: claimed.username || "",
      password: claimed.password || "",
      otp: claimed.otp || "",
    });
    // Fallback dersom brukeren allerede har satt markøren manuelt i et felt som ikke ble gjenkjent
    if (!frameRes || !frameRes.handled) {
      const fallbackTxt = claimed.otp || claimed.username || claimed.password || "";
      if (fallbackTxt) {
        await sendCdp(tabId, "Input.insertText", { text: fallbackTxt });
        await dispatchTrustedKey(tabId, "Enter");
      }
    }
    return;
  }

  if (action === "input") {
    const kind = String(data.kind || "");
    if (kind === "move") {
      await movePointerBy(tabId, Number(data.dx || 0), Number(data.dy || 0));
    } else if (kind === "click") {
      await clickAtPointer(tabId);
    } else if (kind === "scroll") {
      await sendCdp(tabId, "Input.dispatchMouseEvent", {
        type: "mouseWheel",
        x: pointerX,
        y: pointerY,
        deltaX: 0,
        deltaY: Number(data.dy || 0),
      });
    } else if (kind === "key" && data.key) {
      if (data.key === "BrowserBack") {
        try {
          await chrome.tabs.goBack(tabId);
        } catch (_e) {
          await navigateToUrl(MIDIO_HOME_URL);
        }
      } else {
        await dispatchTrustedKey(tabId, String(data.key));
      }
    } else if (kind === "text" && typeof data.text === "string" && data.text.length > 0) {
      await sendCdp(tabId, "Input.insertText", { text: data.text });
      if (data.submit) {
        await dispatchTrustedKey(tabId, "Enter");
      }
    }
  }
}

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (!msg || typeof msg !== "object") return false;
  const tabId = sender && sender.tab ? sender.tab.id : null;
  if (msg.type === "hud_go_home") {
    navigateToUrl(MIDIO_HOME_URL).then(() => sendResponse({ ok: true }));
    return true;
  }
  if (msg.type === "hud_navigate" && msg.url) {
    navigateToUrl(String(msg.url)).then(() => sendResponse({ ok: true }));
    return true;
  }
  if (msg.type === "hud_hover_at" && tabId) {
    hoverAtCoords(tabId, msg.x, msg.y).then(() => sendResponse({ ok: true }));
    return true;
  }
  if (msg.type === "hud_insert_text" && tabId && typeof msg.text === "string") {
    sendCdp(tabId, "Input.insertText", { text: msg.text }).then(() => sendResponse({ ok: true }));
    return true;
  }
  if (msg.type === "hud_key" && tabId && msg.key) {
    dispatchTrustedKey(tabId, String(msg.key)).then(() => sendResponse({ ok: true }));
    return true;
  }
  if (msg.type === "auth_cdp_type" && tabId && typeof msg.text === "string") {
    (async () => {
      if (msg.text.length > 0) {
        await sendCdp(tabId, "Input.insertText", { text: msg.text });
      }
      if (msg.pressEnter) {
        await dispatchTrustedKey(tabId, "Enter");
      }
      sendResponse({ ok: true });
    })();
    return true;
  }
  if (msg.type === "auth_store_step2_password" && tabId && typeof msg.password === "string") {
    pendingStep2Auth = {
      tabId,
      password: msg.password,
      expiresAt: Date.now() + 25000,
    };
    sendResponse({ ok: true });
    return false;
  }
  if (msg.type === "auth_consume_step2_password" && tabId) {
    if (
      pendingStep2Auth.tabId === tabId &&
      pendingStep2Auth.password &&
      Date.now() < pendingStep2Auth.expiresAt
    ) {
      const pw = pendingStep2Auth.password;
      pendingStep2Auth = { tabId: null, password: "", expiresAt: 0 };
      sendResponse({ ok: true, password: pw });
    } else {
      pendingStep2Auth = { tabId: null, password: "", expiresAt: 0 };
      sendResponse({ ok: false });
    }
    return false;
  }
  if (msg.type === "auth_state_report" && tabId) {
    const stage = String(msg.stage || "");
    if (msg.isSubframe) {
      activeSubframeAuthTabId = stage ? tabId : (activeSubframeAuthTabId === tabId ? null : activeSubframeAuthTabId);
    }
    sendHudMessage(tabId, {
      type: "auth_state_update",
      stage,
      isSubframe: Boolean(msg.isSubframe),
      host: String(msg.host || ""),
    });
    sendResponse({ ok: true });
    return false;
  }
  if (msg.type === "hud_trigger_passkey" && tabId) {
    sendHudMessage(tabId, { type: "perform_frame_login", mode: "passkey" }).then((r) =>
      sendResponse({ ok: Boolean(r && r.handled) })
    );
    return true;
  }
  if (msg.type === "hud_get_media_state") {
    fetchStreamingMediaState().then((st) => sendResponse(st));
    return true;
  }
  if (msg.type === "hud_media_action") {
    sendStreamingMediaAction(msg.payload || {}).then((st) => sendResponse(st));
    return true;
  }
  if (msg.type === "hud_toggle_nav_mode" && tabId) {
    navMode = navMode === "spatial" ? "pointer" : "spatial";
    const finalize = () =>
      sendHudMessage(tabId, { type: "mode_changed", mode: navMode, x: pointerX, y: pointerY }).then(() =>
        sendResponse({ ok: true, mode: navMode })
      );
    if (navMode === "spatial") {
      parkPointerAway(tabId).then(finalize);
    } else {
      finalize();
    }
    return true;
  }
  return false;
});

function connectRemoteStream() {
  if (reconnectTimer) {
    clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
  if (eventSource) return;
  try {
    const url = REMOTE_STREAM_URL + "?since=" + encodeURIComponent(String(remoteSeq));
    const es = new EventSource(url);
    eventSource = es;

    es.onmessage = async (ev) => {
      if (!ev || !ev.data) return;
      let msg;
      try {
        msg = JSON.parse(ev.data);
      } catch (_e) {
        return;
      }
      if (typeof msg.seq === "number" && msg.seq >= 0) {
        remoteSeq = msg.seq;
      }
      if (msg.type === "ready" && msg.tv_streaming && msg.tv_streaming.url) {
        const tab = await getPrimaryTab();
        if (tab && isLocalMidioUrl(tab.url || "")) {
          await navigateToUrl(String(msg.tv_streaming.url));
        }
        return;
      }
      if (msg.type === "browser_cmd") {
        await handleBrowserCommand(String(msg.action || ""), msg.payload || {});
        return;
      }
      if (msg.type === "key" && msg.key) {
        const tab = await getPrimaryTab();
        if (tab && !isLocalMidioUrl(tab.url || "")) {
          await handleStreamingCecKey(tab, String(msg.key));
        }
      }
    };

    es.onerror = () => {
      if (es.readyState === 2) {
        try {
          es.close();
        } catch (_e) {}
        if (eventSource === es) eventSource = null;
        reconnectTimer = setTimeout(() => {
          reconnectTimer = null;
          connectRemoteStream();
        }, 900);
      }
    };
  } catch (_err) {
    eventSource = null;
    reconnectTimer = setTimeout(() => {
      reconnectTimer = null;
      connectRemoteStream();
    }, 1500);
  }
}

connectRemoteStream();
chrome.runtime.onConnect.addListener((port) => {
  if (!port || port.name !== "midio-tv-keepalive") return;
  if (!eventSource) connectRemoteStream();
  port.onMessage.addListener(() => {
    if (!eventSource) connectRemoteStream();
  });
});
chrome.tabs.onUpdated.addListener((_tabId, changeInfo) => {
  if (changeInfo && changeInfo.status === "complete" && !eventSource) {
    connectRemoteStream();
  }
});

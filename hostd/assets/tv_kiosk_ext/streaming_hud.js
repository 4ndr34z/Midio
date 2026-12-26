/* Midio Streaming TV HUD (lukket Shadow DOM på NRK TV, Netflix, Prime Video & Disney+)
 * - Viser høy-kontrast smart-peker, hurtigmeny-linje og innebygd norsk skjermtastatur for innlogging/søk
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
    { id: "home", label: "↩ Tilbake til Midio", url: "http://127.0.0.1/?tv_kiosk=1#tv_home=1" },
  ];

  const host = document.createElement("div");
  host.id = "__midio_tv_stream_host__";
  host.style.cssText = "position:fixed;inset:0;pointer-events:none;z-index:2147483646;";
  const shadow = host.attachShadow({ mode: "closed" });

  const style = document.createElement("style");
  style.textContent = `
    * { box-sizing: border-box; font-family: system-ui, -apple-system, sans-serif; }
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
      top: 14px;
      right: 18px;
      display: flex;
      align-items: center;
      gap: 12px;
      padding: 8px 14px;
      border-radius: 9999px;
      background: rgba(9, 9, 11, 0.92);
      border: 1.5px solid rgba(255, 255, 255, 0.22);
      color: #f4f4f5;
      font-size: 12px;
      font-weight: 700;
      box-shadow: 0 10px 28px rgba(0,0,0,0.75);
      pointer-events: auto;
      transition: opacity 0.25s ease;
      z-index: 9;
    }
    .hud-pill.is-faded { opacity: 0; pointer-events: none; }
    .dot { display: inline-block; width: 9px; height: 9px; border-radius: 9999px; margin-right: 5px; }
    .dot-red { background: #f43f5e; }
    .dot-green { background: #10b981; }
    .dot-yellow { background: #fbbf24; }
    .dot-blue { background: #38bdf8; }
    .home-btn {
      cursor: pointer;
      border: none;
      background: rgba(244, 63, 94, 0.2);
      color: #ffe4e6;
      border-radius: 9999px;
      padding: 4px 10px;
      font-size: 12px;
      font-weight: 800;
    }

    .modal-wrap {
      position: fixed;
      inset-inline: 0;
      bottom: 0;
      display: flex;
      justify-content: center;
      padding: 18px;
      background: linear-gradient(180deg, rgba(0,0,0,0) 0%, rgba(0,0,0,0.82) 28%);
      pointer-events: auto;
      z-index: 12;
    }
    .modal-wrap.hidden { display: none; }
    .panel {
      width: 100%;
      max-width: 820px;
      background: rgba(9, 9, 11, 0.97);
      border: 2px solid rgba(56, 189, 248, 0.55);
      border-radius: 24px;
      padding: 16px 18px;
      color: #ffffff;
      box-shadow: 0 20px 50px rgba(0,0,0,0.9);
    }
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
      grid-template-columns: repeat(5, minmax(0, 1fr));
      gap: 6px;
      margin-top: 8px;
    }
    .svc-row {
      display: grid;
      grid-template-columns: repeat(5, minmax(0, 1fr));
      gap: 8px;
      margin-top: 8px;
    }
    .kbtn {
      border: 1.5px solid rgba(255,255,255,0.16);
      background: rgba(255,255,255,0.08);
      color: #ffffff;
      border-radius: 12px;
      padding: 10px 6px;
      font-size: 14px;
      font-weight: 800;
      text-align: center;
      cursor: pointer;
    }
    .kbtn.is-focused {
      outline: 3px solid #ffffff;
      box-shadow: 0 0 0 4px #38bdf8;
      background: #0284c7;
    }
    .kbtn.primary {
      background: #f59e0b;
      color: #09090b;
      border-color: #fbbf24;
    }
  `;
  shadow.appendChild(style);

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
  homeBtn.appendChild(makeHudItem("dot-red", "Tilbake til Midio"));
  homeBtn.addEventListener("click", () => {
    chrome.runtime.sendMessage({ type: "hud_go_home" });
  });
  const modeSpan = makeHudItem("dot-yellow", "Modus: Peker");
  hudPill.appendChild(homeBtn);
  hudPill.appendChild(makeHudItem("dot-green", "Tastatur"));
  hudPill.appendChild(modeSpan);
  hudPill.appendChild(makeHudItem("dot-blue", "Bytt tjeneste"));
  shadow.appendChild(hudPill);

  const modalWrap = document.createElement("div");
  modalWrap.className = "modal-wrap hidden";
  const panelEl = document.createElement("div");
  panelEl.className = "panel";
  modalWrap.appendChild(panelEl);
  shadow.appendChild(modalWrap);

  (document.documentElement || document.body).appendChild(host);

  let hudTimer = null;
  let cursorTimer = null;
  let overlayState = "none"; // "none" | "kbd" | "switcher"
  let kbdUpper = false;
  let kbdRows = []; // 2D array of { label, onPick, el }
  let focusR = 0;
  let focusC = 0;

  function wakeHud(showCursor) {
    hudPill.classList.remove("is-faded");
    if (hudTimer) clearTimeout(hudTimer);
    hudTimer = setTimeout(() => {
      if (overlayState === "none") hudPill.classList.add("is-faded");
    }, 4500);

    if (showCursor) {
      cursorEl.classList.remove("is-hidden");
      if (cursorTimer) clearTimeout(cursorTimer);
      cursorTimer = setTimeout(() => {
        cursorEl.classList.add("is-hidden");
      }, 3400);
    }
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
    wakeHud(false);
  }

  function openSwitcher() {
    overlayState = "switcher";
    clearChildren(panelEl);
    const head = document.createElement("div");
    head.className = "panel-head";
    head.textContent = "VELG STRØMMETJENESTE (Piler + OK • Tilbake lukker)";
    panelEl.appendChild(head);

    const rowEl = document.createElement("div");
    rowEl.className = "svc-row";
    const rowItems = [];
    SERVICES.forEach((sv) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "kbtn" + (sv.id === "home" ? " primary" : "");
      b.textContent = sv.label;
      const pick = () => {
        closeOverlay();
        if (sv.id === "home") {
          chrome.runtime.sendMessage({ type: "hud_go_home" });
        } else {
          chrome.runtime.sendMessage({ type: "hud_navigate", url: sv.url });
        }
      };
      b.addEventListener("click", pick);
      rowEl.appendChild(b);
      rowItems.push({ el: b, onPick: pick });
    });
    panelEl.appendChild(rowEl);
    kbdRows = [rowItems];
    focusR = 0;
    focusC = 0;
    syncGridFocus();
    modalWrap.classList.remove("hidden");
    hudPill.classList.remove("is-faded");
  }

  function openKeyboard() {
    overlayState = "kbd";
    clearChildren(panelEl);
    const head = document.createElement("div");
    head.className = "panel-head";
    head.textContent = "TV-SKJERMTASTATUR FOR INNLOGGING & SØK (Piler + OK • Tilbake lukker)";
    panelEl.appendChild(head);

    const charRows = [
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
        const disp = kbdUpper ? ch.toUpperCase() : ch;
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
      panelEl.appendChild(rDiv);
      kbdRows.push(rList);
    });

    const botDiv = document.createElement("div");
    botDiv.className = "kbd-bottom";
    const botSpecs = [
      {
        label: kbdUpper ? "⇧ a→a" : "⇧ a→A",
        cls: "",
        onPick: () => {
          kbdUpper = !kbdUpper;
          openKeyboard();
          focusR = 4;
          focusC = 0;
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
        label: "⌫ Slett",
        cls: "",
        onPick: () => ({ action: "backspace" }),
      },
      {
        label: "⏎ Enter / Søk",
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
    panelEl.appendChild(botDiv);
    kbdRows.push(botList);

    focusR = 1;
    focusC = 0;
    syncGridFocus();
    modalWrap.classList.remove("hidden");
    hudPill.classList.remove("is-faded");
  }

  wakeHud(false);

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (!msg || typeof msg !== "object") return false;

    if (msg.type === "get_viewport") {
      sendResponse({ vw: window.innerWidth || 1920, vh: window.innerHeight || 1080 });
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
      cursorEl.classList.add("is-clicking");
      setTimeout(() => cursorEl.classList.remove("is-clicking"), 140);
      setTimeout(() => {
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
      }, 120);
      sendResponse({ ok: true });
      return false;
    }

    if (msg.type === "mode_changed") {
      modeSpan.lastChild.nodeValue = msg.mode === "arrows" ? "Modus: Video/Piler" : "Modus: Peker";
      wakeHud(msg.mode === "pointer");
      sendResponse({ ok: true });
      return false;
    }

    if (msg.type === "cec_key") {
      const k = msg.key;
      if (k === "f_green") {
        if (overlayState === "kbd") closeOverlay();
        else openKeyboard();
        sendResponse({ handled: true, action: "noop" });
        return false;
      }
      if (k === "f_blue") {
        if (overlayState === "switcher") closeOverlay();
        else openSwitcher();
        sendResponse({ handled: true, action: "noop" });
        return false;
      }

      if (overlayState !== "none" && kbdRows.length > 0) {
        if (k === "back") {
          closeOverlay();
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

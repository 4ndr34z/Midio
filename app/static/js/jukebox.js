/* Midio Sosial «Jukebox / Fest-kø» (/jukebox) – 100 % lokal og streng CSP-kompatibel */
(() => {
  "use strict";

  let csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute("content") || "";
  const tx = (nb, en) => (document.documentElement.lang === "en" ? en : nb);
  let jbConnDegraded = false;

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }

  function clearEl(node) {
    while (node && node.firstChild) node.removeChild(node.firstChild);
  }

  function clearErrorBannerIfHealed() {
    const box = document.getElementById("jb-toast");
    if (box && box.dataset.isError === "1") {
      box.classList.add("hidden");
      box.dataset.isError = "0";
    }
  }

  async function api(url, method = "GET", body = null, _retried = false) {
    const ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
    const timer = ctrl ? setTimeout(() => ctrl.abort(), method === "GET" ? 10000 : 18000) : null;
    const opts = {
      method,
      cache: "no-store",
      credentials: "same-origin",
      headers: { Accept: "application/json" },
      signal: ctrl ? ctrl.signal : undefined,
    };
    if (method !== "GET" && csrfToken) opts.headers["X-CSRF-Token"] = csrfToken;
    if (body !== null) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    try {
      const resp = await fetch(url, opts);
      if (timer) clearTimeout(timer);
      const data = await resp.json().catch(() => ({}));
      if (data && typeof data.csrf_token === "string" && data.csrf_token) {
        csrfToken = data.csrf_token;
      }
      if (!resp.ok || data.ok === false) {
        if (!_retried && method !== "GET" && (resp.status === 400 || resp.status === 403) && /csrf/i.test(String(data.error || ""))) {
          const st = await fetch("/api/player/status", { cache: "no-store", credentials: "same-origin" }).then((r) => r.json()).catch(() => null);
          if (st && st.csrf_token) {
            csrfToken = st.csrf_token;
            return api(url, method, body, true);
          }
        }
        if (!_retried && method === "GET" && resp.status >= 502 && resp.status <= 504) {
          await new Promise((r) => setTimeout(r, 450));
          return api(url, method, body, true);
        }
        const err = new Error(
          resp.status >= 502 && resp.status <= 504
            ? tx("Gjenoppretter kontakt med Midio…", "Reconnecting to Midio…")
            : (data.error || `HTTP ${resp.status}`)
        );
        err.status = resp.status;
        err.payload = data;
        err.transient = resp.status >= 502 && resp.status <= 504;
        if (err.transient) jbConnDegraded = true;
        throw err;
      }
      if (jbConnDegraded) {
        jbConnDegraded = false;
        clearErrorBannerIfHealed();
      }
      return data;
    } catch (err) {
      if (timer) clearTimeout(timer);
      const isNet = !err.status;
      if (!_retried && method === "GET" && isNet) {
        await new Promise((r) => setTimeout(r, 450));
        return api(url, method, body, true);
      }
      if (isNet) {
        jbConnDegraded = true;
        const friendly = new Error(tx("Gjenoppretter kontakt med Midio…", "Reconnecting to Midio…"));
        friendly.transient = true;
        throw friendly;
      }
      throw err;
    }
  }

  function showBanner(msg, isError = false) {
    const box = document.getElementById("jb-toast");
    if (!box) return;
    box.textContent = msg;
    box.dataset.isError = isError ? "1" : "0";
    box.className = isError
      ? "mt-2 rounded-xl border border-rose-400/35 bg-rose-500/15 px-3 py-2 text-xs font-bold text-rose-200"
      : "mt-2 rounded-xl border border-emerald-400/30 bg-emerald-500/15 px-3 py-2 text-xs font-bold text-emerald-200";
    clearTimeout(showBanner._t);
    showBanner._t = setTimeout(() => box.classList.add("hidden"), 3800);
  }

  function renderQueue(queue) {
    const list = document.getElementById("jb-queue-list");
    const cnt = document.getElementById("jb-queue-count");
    if (cnt) cnt.textContent = String((queue || []).length);
    if (!list) return;
    clearEl(list);
    if (!Array.isArray(queue) || queue.length === 0) {
      list.appendChild(
        el(
          "p",
          "rounded-2xl border border-dashed border-white/10 p-5 text-center text-xs text-zinc-400",
          tx("Køen er tom – søk over og legg til kveldens første ønskelåt!", "Queue is empty — search above and add tonight's first song!")
        )
      );
      return;
    }

    queue.forEach((item, idx) => {
      const row = el("div", "flex items-center justify-between gap-3 rounded-2xl border border-white/[0.07] bg-white/[0.04] px-3.5 py-2.5");
      const left = el("div", "flex min-w-0 items-center gap-3");
      left.appendChild(el("span", "w-5 shrink-0 font-mono text-xs font-black text-amber-300", `${idx + 1}.`));
      const meta = el("div", "min-w-0");
      meta.appendChild(el("p", "truncate text-sm font-bold text-white", item.title || "—"));
      const subParts = [item.artist, item.added_by ? `${tx("fra", "by")} ${item.added_by}` : ""].filter(Boolean);
      meta.appendChild(el("p", "truncate text-[11px] text-zinc-400", subParts.join(" · ")));
      left.appendChild(meta);

      const voteBtn = el(
        "button",
        "shrink-0 rounded-full border border-amber-400/35 bg-amber-500/15 px-3.5 py-1.5 font-mono text-xs font-black text-amber-200 hover:bg-amber-500/25 active:scale-95",
        `▲ ${item.votes || 1}`
      );
      voteBtn.type = "button";
      voteBtn.addEventListener("click", async () => {
        voteBtn.disabled = true;
        try {
          const res = await api("/api/player/jukebox/guest-vote", "POST", { item_id: item.id });
          renderQueue(res.jukebox?.queue || []);
        } catch (err) {
          showBanner(err.message, true);
        } finally {
          voteBtn.disabled = false;
        }
      });

      row.appendChild(left);
      row.appendChild(voteBtn);
      list.appendChild(row);
    });
  }

  function renderSearchResults(results) {
    const wrap = document.getElementById("jb-search-results");
    if (!wrap) return;
    clearEl(wrap);
    if (!Array.isArray(results) || results.length === 0) {
      wrap.appendChild(el("p", "py-3 text-center text-xs text-zinc-400", tx("Ingen treff.", "No matches found.")));
      return;
    }

    results.forEach((it) => {
      const row = el("div", "flex items-center justify-between gap-3 rounded-2xl border border-white/[0.07] bg-white/[0.04] px-3.5 py-2.5");
      const meta = el("div", "min-w-0 flex-1");
      const top = el("div", "flex items-center gap-2");
      top.appendChild(el("span", "rounded-full bg-white/10 px-2 py-0.5 font-mono text-[10px] font-bold text-amber-300", it.badge || "FLAC"));
      top.appendChild(el("p", "truncate text-sm font-bold text-white", it.title || "—"));
      meta.appendChild(top);
      meta.appendChild(el("p", "truncate text-[11px] text-zinc-400", [it.artist, it.album].filter(Boolean).join(" • ")));

      const addBtn = el(
        "button",
        "shrink-0 rounded-full bg-gradient-to-r from-amber-400 to-amber-500 px-3.5 py-1.5 text-xs font-black text-zinc-950 shadow transition hover:brightness-105 active:scale-95",
        tx("+ I kø", "+ Queue")
      );
      addBtn.type = "button";
      addBtn.addEventListener("click", async () => {
        addBtn.disabled = true;
        const guestName = (document.getElementById("jb-guest-name")?.value || "").trim();
        if (guestName) {
          try {
            localStorage.setItem("midio_jb_name", guestName);
          } catch (_) {}
        }
        try {
          const res = await api("/api/player/jukebox/guest-add", "POST", { ...it, guest_name: guestName });
          renderQueue(res.jukebox?.queue || []);
          showBanner(
            res.upvoted_existing
              ? tx(`Stemte opp «${it.title}» i køen!`, `Upvoted "${it.title}" in queue!`)
              : tx(`La til «${it.title}» i fest-køen!`, `Added "${it.title}" to party queue!`)
          );
        } catch (err) {
          showBanner(err.message, true);
        } finally {
          addBtn.disabled = false;
        }
      });

      row.appendChild(meta);
      row.appendChild(addBtn);
      wrap.appendChild(row);
    });
  }

  async function refreshState() {
    const root = document.getElementById("jukebox-root");
    if (!root || root.dataset.enabled !== "1") return;
    try {
      const data = await api("/api/player/jukebox/guest-state");
      document.getElementById("jukebox-pin-box")?.classList.add("hidden");
      document.getElementById("jukebox-main-wrap")?.classList.remove("hidden");
      const np = data.now_playing || {};
      const titleEl = document.getElementById("jb-now-title");
      const artistEl = document.getElementById("jb-now-artist");
      const artEl = document.getElementById("jb-now-art");
      if (titleEl) titleEl.textContent = np.playing ? (np.title || tx("Spiller nå", "Now playing")) : tx("Klar for kveldens første låt", "Ready for tonight's first track");
      if (artistEl) artistEl.textContent = np.playing ? ([np.artist, np.album].filter(Boolean).join(" • ") || "Midio") : "Midio Jukebox";
      if (artEl) artEl.src = np.artwork_url || "/static/icons/icon-192.png?v=7.9";
      renderQueue(data.queue || []);
    } catch (err) {
      if (err.status === 401) {
        document.getElementById("jukebox-pin-box")?.classList.remove("hidden");
        document.getElementById("jukebox-main-wrap")?.classList.add("hidden");
      }
    }
  }

  async function runSearch(query) {
    try {
      const data = await api(`/api/player/jukebox/guest-search?q=${encodeURIComponent(query || "")}`);
      renderSearchResults(data.results || []);
    } catch (err) {
      showBanner(err.message, true);
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    try {
      const savedName = localStorage.getItem("midio_jb_name") || "";
      const nameInp = document.getElementById("jb-guest-name");
      if (nameInp && savedName) nameInp.value = savedName;
    } catch (_) {}

    document.getElementById("jukebox-pin-form")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const pin = (document.getElementById("jukebox-pin-input")?.value || "").trim();
      const errEl = document.getElementById("jukebox-pin-err");
      if (errEl) errEl.classList.add("hidden");
      try {
        await api("/api/player/jukebox/guest-auth", "POST", { pin });
        await refreshState();
        runSearch("");
      } catch (err) {
        if (errEl) {
          errEl.textContent = err.message;
          errEl.classList.remove("hidden");
        }
      }
    });

    document.getElementById("jb-search-form")?.addEventListener("submit", (ev) => {
      ev.preventDefault();
      const q = (document.getElementById("jb-search-input")?.value || "").trim();
      runSearch(q);
    });

    const root = document.getElementById("jukebox-root");
    if (root?.dataset.enabled === "1") {
      refreshState().then(() => {
        if (!document.getElementById("jukebox-main-wrap")?.classList.contains("hidden")) {
          runSearch("");
        }
      });
      setInterval(refreshState, 4000);
    }
  });
})();

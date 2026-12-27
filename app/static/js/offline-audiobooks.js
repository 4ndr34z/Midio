/* Midio Offline Lydbok-motor («På farten»-modus + 1-trykks Lokal/Hjemme-bytte)
 * - 100 % lokal, null CDN, null innerHTML, null inline style=""
 * - Lagrer lydbøker i 4 MB ArrayBuffer-blokker i IndexedDB (midio_offline_ab_v1) for < 8 MB RAM-bruk på iOS/Android
 * - Strømmer lokalt via Service Worker HTTP 206 Partial Content (/offline-media/audiobooks/...)
 * - Støtter kapitler, hastighet (0.75x–2.0x med tonehøydebevaring), sovetimer ved kapittelslutt, bokmerker,
 *   Smart Auto-Rewind, låseskjerm / AirPods / CarPlay (MediaSession) og automatisk synk tilbake til huset.
 */
(() => {
  "use strict";

  const IDB_NAME = "midio_offline_ab_v1";
  const IDB_VERSION = 1;
  const CHUNK_BYTES = 4 * 1024 * 1024; // 4 MB per blokk

  const activeDownloads = new Map(); // bookUid -> { abortCtrl }
  const listeners = new Set();

  function emitChange(eventType, detail = {}) {
    listeners.forEach((fn) => {
      try {
        fn(eventType, detail);
      } catch (_e) {}
    });
  }

  function onStateChange(fn) {
    if (typeof fn === "function") listeners.add(fn);
    return () => listeners.delete(fn);
  }

  function computeSmartRewindSec(pausedSec) {
    const s = Math.max(0, Number(pausedSec) || 0);
    if (s < 180) return 0;
    if (s < 3600) return 5;
    if (s < 86400) return 15;
    return 30;
  }

  function canPlayOpusNatively() {
    try {
      const a = document.createElement("audio");
      const r1 = a.canPlayType('audio/ogg; codecs="opus"');
      const r2 = a.canPlayType("audio/opus");
      return Boolean((r1 && r1 !== "no") || (r2 && r2 !== "no"));
    } catch (_e) {
      return false;
    }
  }

  function openDb() {
    return new Promise((resolve, reject) => {
      if (typeof indexedDB === "undefined") {
        reject(new Error("IndexedDB er ikke tilgjengelig i denne nettleseren."));
        return;
      }
      const req = indexedDB.open(IDB_NAME, IDB_VERSION);
      req.onupgradeneeded = () => {
        const db = req.result;
        if (!db.objectStoreNames.contains("books")) {
          db.createObjectStore("books", { keyPath: "book_uid" });
        }
        if (!db.objectStoreNames.contains("audio_chunks")) {
          db.createObjectStore("audio_chunks");
        }
        if (!db.objectStoreNames.contains("local_progress")) {
          db.createObjectStore("local_progress", { keyPath: "id" });
        }
        if (!db.objectStoreNames.contains("local_bookmarks")) {
          db.createObjectStore("local_bookmarks", { keyPath: "local_id" });
        }
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error || new Error("Kunne ikke åpne lokalt lydboklager."));
    });
  }

  async function idbGet(storeName, key) {
    const db = await openDb();
    try {
      return await new Promise((resolve, reject) => {
        const tx = db.transaction(storeName, "readonly");
        const r = tx.objectStore(storeName).get(key);
        r.onsuccess = () => resolve(r.result);
        r.onerror = () => reject(r.error);
      });
    } finally {
      db.close();
    }
  }

  async function idbGetAll(storeName) {
    const db = await openDb();
    try {
      return await new Promise((resolve, reject) => {
        const tx = db.transaction(storeName, "readonly");
        const r = tx.objectStore(storeName).getAll();
        r.onsuccess = () => resolve(Array.isArray(r.result) ? r.result : []);
        r.onerror = () => reject(r.error);
      });
    } finally {
      db.close();
    }
  }

  async function idbPut(storeName, val, explicitKey = undefined) {
    const db = await openDb();
    try {
      await new Promise((resolve, reject) => {
        const tx = db.transaction(storeName, "readwrite");
        const st = tx.objectStore(storeName);
        if (explicitKey !== undefined) st.put(val, explicitKey);
        else st.put(val);
        tx.oncomplete = () => resolve();
        tx.onerror = () => reject(tx.error);
      });
    } finally {
      db.close();
    }
  }

  async function idbDelete(storeName, key) {
    const db = await openDb();
    try {
      await new Promise((resolve, reject) => {
        const tx = db.transaction(storeName, "readwrite");
        tx.objectStore(storeName).delete(key);
        tx.oncomplete = () => resolve();
        tx.onerror = () => reject(tx.error);
      });
    } finally {
      db.close();
    }
  }

  function stripCoverBuf(rec) {
    if (!rec) return null;
    const copy = { ...rec };
    delete copy.cover_buf;
    copy.offline_cover_url = rec.has_cover
      ? `/offline-media/covers/${encodeURIComponent(rec.book_uid)}`
      : "/static/icons/icon-512.png?v=7.9";
    copy.cover_url = copy.offline_cover_url;
    copy.offline_state = rec.state || "ready";
    copy.is_downloaded = rec.state === "ready";
    return copy;
  }

  async function getLocalProgress(profileSlug, bookUid) {
    const p = String(profileSlug || "felles");
    return (await idbGet("local_progress", `${p}::${bookUid}`).catch(() => null)) || null;
  }

  async function saveLocalProgress(profileSlug, book, patch = {}) {
    const pSlug = String(profileSlug || "felles");
    const bookUid = String(book?.book_uid || patch.book_uid || "");
    if (!bookUid) return null;
    const id = `${pSlug}::${bookUid}`;
    const existing = (await idbGet("local_progress", id).catch(() => null)) || {};
    const dur = Math.max(1, Number(book?.duration_sec || patch.book_duration_sec || existing.book_duration_sec || 1));
    const pos = Math.max(0, Number(patch.book_position_sec ?? existing.book_position_sec ?? 0));
    const spd = Math.max(0.75, Math.min(2.0, Number(patch.playback_speed ?? existing.playback_speed ?? 1.0)));
    const completed =
      patch.completed !== undefined
        ? Boolean(patch.completed)
        : Boolean(existing.completed && pos >= dur - 15) || Boolean(dur > 60 && pos >= Math.max(dur - 15, Math.round(dur * 0.992)));
    const nowEpoch = Date.now() / 1000;

    const record = {
      id,
      profile_slug: pSlug,
      book_uid: bookUid,
      book_title: String(book?.title || patch.book_title || existing.book_title || "Lydbok"),
      author: String(book?.author || patch.author || existing.author || ""),
      narrator: String(book?.narrator || patch.narrator || existing.narrator || ""),
      source_kind: String(book?.source_kind || patch.source_kind || existing.source_kind || "local"),
      rel_path: String(book?.rel_path || patch.rel_path || existing.rel_path || ""),
      chapter_index: Math.max(0, Number(patch.chapter_index ?? existing.chapter_index ?? 0)),
      chapter_title: String(patch.chapter_title ?? existing.chapter_title ?? ""),
      book_position_sec: pos,
      book_duration_sec: dur,
      percent: completed ? 100 : Math.min(100, Math.round((pos / dur) * 100)),
      playback_speed: spd,
      completed,
      last_paused_epoch: patch.mark_paused ? nowEpoch : Number(existing.last_paused_epoch || nowEpoch),
      updated_epoch: Number(patch.updated_epoch || nowEpoch),
      dirty: patch.dirty !== undefined ? Boolean(patch.dirty) : true,
    };
    await idbPut("local_progress", record);
    return record;
  }

  async function listLocalBookmarks(profileSlug, bookUid) {
    const pSlug = String(profileSlug || "felles");
    const all = await idbGetAll("local_bookmarks").catch(() => []);
    return all
      .filter((b) => b.profile_slug === pSlug && b.book_uid === bookUid)
      .sort((a, b) => (Number(a.book_position_sec) || 0) - (Number(b.book_position_sec) || 0));
  }

  async function addLocalBookmark(profileSlug, { book_uid, book_position_sec, chapter_index = 0, chapter_title = "", note = "", kind = "manual" }) {
    const pSlug = String(profileSlug || "felles");
    const localId = `lbm_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
    const rec = {
      id: localId,
      local_id: localId,
      profile_slug: pSlug,
      book_uid: String(book_uid || ""),
      book_position_sec: Math.max(0, Math.round(Number(book_position_sec) || 0)),
      chapter_index: Math.max(0, Number(chapter_index) || 0),
      chapter_title: String(chapter_title || ""),
      note: String(note || "Bokmerke").slice(0, 220),
      kind: kind === "sleep_guard" ? "sleep_guard" : "manual",
      created_epoch: Date.now() / 1000,
      dirty: true,
    };
    await idbPut("local_bookmarks", rec);
    emitChange("bookmarks", { book_uid: rec.book_uid });
    return rec;
  }

  async function removeLocalBookmark(localId) {
    await idbDelete("local_bookmarks", String(localId || ""));
    emitChange("bookmarks", {});
  }

  async function listOfflineBooks(profileSlug = "felles") {
    const [rawBooks, allProg] = await Promise.all([
      idbGetAll("books").catch(() => []),
      idbGetAll("local_progress").catch(() => []),
    ]);
    const pSlug = String(profileSlug || "felles");
    const progMap = new Map();
    allProg.forEach((pr) => {
      if (pr.profile_slug === pSlug) progMap.set(pr.book_uid, pr);
    });

    return rawBooks.map((rb) => {
      const clean = stripCoverBuf(rb);
      const lp = progMap.get(rb.book_uid);
      if (lp) {
        const dur = Math.max(1, Number(clean.duration_sec || lp.book_duration_sec || 1));
        const pos = Math.max(0, Number(lp.book_position_sec || 0));
        clean.progress = {
          book_position_sec: pos,
          book_duration_sec: dur,
          percent: lp.completed ? 100 : Math.min(100, Math.round((pos / dur) * 100)),
          chapter_index: Number(lp.chapter_index || 0),
          chapter_title: String(lp.chapter_title || ""),
          playback_speed: Number(lp.playback_speed || 1.0),
          completed: Boolean(lp.completed),
          updated_epoch: Number(lp.updated_epoch || 0),
          last_paused_epoch: Number(lp.last_paused_epoch || 0),
        };
      }
      return clean;
    });
  }

  async function getOfflineBookDetail(bookUid, profileSlug = "felles") {
    const rb = await idbGet("books", bookUid).catch(() => null);
    if (!rb) return null;
    const book = stripCoverBuf(rb);
    const lp = await getLocalProgress(profileSlug, bookUid);
    if (lp) {
      const dur = Math.max(1, Number(book.duration_sec || lp.book_duration_sec || 1));
      const pos = Math.max(0, Number(lp.book_position_sec || 0));
      book.progress = {
        book_position_sec: pos,
        book_duration_sec: dur,
        percent: lp.completed ? 100 : Math.min(100, Math.round((pos / dur) * 100)),
        chapter_index: Number(lp.chapter_index || 0),
        chapter_title: String(lp.chapter_title || ""),
        playback_speed: Number(lp.playback_speed || 1.0),
        completed: Boolean(lp.completed),
        updated_epoch: Number(lp.updated_epoch || 0),
        last_paused_epoch: Number(lp.last_paused_epoch || 0),
      };
    }
    const bookmarks = await listLocalBookmarks(profileSlug, bookUid);
    return { book, bookmarks };
  }

  async function getStorageSummary() {
    const books = await idbGetAll("books").catch(() => []);
    let usedByBooks = 0;
    let readyCount = 0;
    books.forEach((b) => {
      usedByBooks += Math.max(0, Number(b.downloaded_bytes) || 0);
      if (b.state === "ready") readyCount += 1;
    });
    let quotaBytes = 0;
    if (navigator.storage && typeof navigator.storage.estimate === "function") {
      try {
        const est = await navigator.storage.estimate();
        quotaBytes = Math.max(0, Number(est.quota) || 0);
      } catch (_e) {}
    }
    return {
      ready_count: readyCount,
      total_records: books.length,
      used_bytes: usedByBooks,
      quota_bytes: quotaBytes,
    };
  }

  function isDownloading(bookUid) {
    return activeDownloads.has(bookUid);
  }

  function pauseDownload(bookUid) {
    const entry = activeDownloads.get(bookUid);
    if (entry && entry.abortCtrl) {
      entry.pausedByUser = true;
      try {
        entry.abortCtrl.abort();
      } catch (_e) {}
    }
  }

  async function deleteOfflineBook(bookUid) {
    pauseDownload(bookUid);
    if (player.book && player.book.book_uid === bookUid && player.usingOfflineMedia) {
      player.stop();
    }
    const existing = await idbGet("books", bookUid).catch(() => null);
    const db = await openDb();
    try {
      await new Promise((resolve, reject) => {
        const tx = db.transaction(["books", "audio_chunks"], "readwrite");
        tx.objectStore("books").delete(bookUid);
        const chunkStore = tx.objectStore("audio_chunks");
        if (existing && Array.isArray(existing.files)) {
          existing.files.forEach((fe) => {
            const maxC = Math.max(1, Number(fe.total_chunks || 256));
            for (let c = 0; c <= maxC; c += 1) {
              chunkStore.delete(`${bookUid}::${fe.file_index}::${c}`);
            }
          });
        }
        tx.oncomplete = () => resolve();
        tx.onerror = () => reject(tx.error);
      });
    } finally {
      db.close();
    }
    emitChange("download", { book_uid: bookUid, state: "deleted", percent: 0 });
  }

  async function downloadBookForOffline(bookUid, profileSlug = "felles") {
    if (!bookUid || activeDownloads.has(bookUid)) return;
    if (navigator.storage && typeof navigator.storage.persist === "function") {
      navigator.storage.persist().catch(() => {});
    }

    const abortCtrl = new AbortController();
    const dlHandle = { abortCtrl, pausedByUser: false };
    activeDownloads.set(bookUid, dlHandle);

    try {
      const metaResp = await fetch(
        `/api/player/audiobooks/${encodeURIComponent(bookUid)}?profile=${encodeURIComponent(profileSlug)}`,
        { credentials: "same-origin", signal: abortCtrl.signal }
      );
      const metaJson = await metaResp.json();
      if (!metaResp.ok || !metaJson || !metaJson.ok || !metaJson.book) {
        throw new Error((metaJson && metaJson.error) || "Kunne ikke hente bokinformasjon.");
      }
      const srvBook = metaJson.book;
      const srvFiles = Array.isArray(srvBook.files) ? srvBook.files : [];
      if (!srvFiles.length) {
        throw new Error("Lydboken inneholder ingen nedlastbare lydfiler.");
      }

      const prevRec = await idbGet("books", bookUid).catch(() => null);
      let coverBuf = prevRec?.cover_buf || null;
      let coverMime = prevRec?.cover_mime || "image/jpeg";
      if (!coverBuf && srvBook.cover_url) {
        try {
          const cResp = await fetch(srvBook.cover_url, { credentials: "same-origin", signal: abortCtrl.signal });
          if (cResp.ok) {
            coverMime = cResp.headers.get("Content-Type") || "image/jpeg";
            coverBuf = await cResp.arrayBuffer();
          }
        } catch (_e) {}
      }

      const opusSupported = canPlayOpusNatively();
      const prevFilesMap = new Map((prevRec?.files || []).map((f) => [Number(f.file_index), f]));
      const filesPlan = srvFiles.map((sf, idx) => {
        const fIdx = Number(sf.file_index ?? idx);
        const oldF = prevFilesMap.get(fIdx);
        const useAac = Boolean(sf.needs_ios_aac && !opusSupported);
        const estBytes = Math.max(0, Number(oldF?.actual_size_bytes || sf.size_bytes || 0));
        return {
          file_index: fIdx,
          start_sec: Number(sf.start_sec || 0),
          end_sec: Number(sf.end_sec || 0),
          duration_sec: Math.max(1, Number(sf.duration_sec || 1)),
          size_bytes: Math.max(0, Number(sf.size_bytes || 0)),
          actual_size_bytes: estBytes,
          mime_type: useAac ? "audio/mp4" : String(sf.mime_type || "audio/mp4"),
          transcoded_aac: useAac,
          chunk_size: CHUNK_BYTES,
          total_chunks: estBytes > 0 ? Math.max(1, Math.ceil(estBytes / CHUNK_BYTES)) : 0,
          downloaded_chunks: Number(oldF?.downloaded_chunks || 0),
        };
      });

      const computeDownloadedBytes = () =>
        filesPlan.reduce((sum, f) => {
          const full = Math.max(0, f.actual_size_bytes || f.size_bytes || 0);
          if (f.total_chunks > 0 && f.downloaded_chunks >= f.total_chunks) return sum + full;
          return sum + Math.min(full, f.downloaded_chunks * CHUNK_BYTES);
        }, 0);

      const computeTotalBytes = () =>
        Math.max(
          1,
          filesPlan.reduce((sum, f) => sum + Math.max(0, f.actual_size_bytes || f.size_bytes || 0), 0)
        );

      const persistBookRecord = async (stateStr) => {
        const dlBytes = computeDownloadedBytes();
        const totBytes = computeTotalBytes();
        const rec = {
          book_uid: srvBook.book_uid,
          content_sig: srvBook.content_sig || "",
          source_kind: srvBook.source_kind || "local",
          rel_path: srvBook.rel_path || "",
          title: srvBook.title || "Lydbok",
          author: srvBook.author || "",
          narrator: srvBook.narrator || "",
          description: srvBook.description || "",
          series: srvBook.series || "",
          codec: srvBook.codec || "M4B",
          file_count: filesPlan.length,
          chapter_count: Number(srvBook.chapter_count || (srvBook.chapters || []).length || 1),
          duration_sec: Math.max(1, Number(srvBook.duration_sec || 1)),
          chapters: Array.isArray(srvBook.chapters) ? srvBook.chapters : [],
          files: filesPlan,
          has_cover: Boolean(coverBuf && coverBuf.byteLength > 0),
          cover_buf: coverBuf,
          cover_mime: coverMime,
          state: stateStr,
          downloaded_bytes: dlBytes,
          total_bytes: totBytes,
          updated_epoch: Date.now() / 1000,
        };
        await idbPut("books", rec);
        const pct = stateStr === "ready" ? 100 : Math.min(99, Math.round((dlBytes / totBytes) * 100));
        emitChange("download", {
          book_uid: bookUid,
          state: stateStr,
          downloaded_bytes: dlBytes,
          total_bytes: totBytes,
          percent: pct,
        });
        return rec;
      };

      // Synkroniser også nåværende posisjon fra server ned til lokal lagring hvis vi ikke har en nyere lokal posisjon
      if (srvBook.progress) {
        const curLp = await getLocalProgress(profileSlug, bookUid);
        const srvEpoch = Number(srvBook.progress.updated_epoch || srvBook.progress.last_paused_epoch || 0);
        if (!curLp || srvEpoch > Number(curLp.updated_epoch || 0)) {
          await saveLocalProgress(profileSlug, srvBook, {
            ...srvBook.progress,
            updated_epoch: srvEpoch || Date.now() / 1000,
            dirty: false,
          });
        }
      }

      await persistBookRecord("downloading");

      for (let i = 0; i < filesPlan.length; i += 1) {
        const fp = filesPlan[i];
        const fileUrl = `/api/player/audiobooks/${encodeURIComponent(bookUid)}/file/${fp.file_index}${fp.transcoded_aac ? "?transcode=aac" : ""}`;
        let cIdx = 0;

        while (true) {
          if (abortCtrl.signal.aborted) throw new DOMException("Aborted", "AbortError");
          const chunkKey = `${bookUid}::${fp.file_index}::${cIdx}`;
          if (fp.total_chunks > 0 && cIdx < fp.downloaded_chunks) {
            const existingChunk = await idbGet("audio_chunks", chunkKey).catch(() => null);
            if (existingChunk && existingChunk.byteLength > 0) {
              cIdx += 1;
              if (cIdx >= fp.total_chunks) break;
              continue;
            }
          }

          const byteStart = cIdx * CHUNK_BYTES;
          const byteEnd =
            fp.actual_size_bytes > 0
              ? Math.min(fp.actual_size_bytes - 1, byteStart + CHUNK_BYTES - 1)
              : byteStart + CHUNK_BYTES - 1;

          const resp = await fetch(fileUrl, {
            method: "GET",
            credentials: "same-origin",
            headers: { Range: `bytes=${byteStart}-${byteEnd}` },
            signal: abortCtrl.signal,
          });

          if (!resp.ok && resp.status !== 206) {
            throw new Error(`Nedlasting feilet (HTTP ${resp.status}).`);
          }

          if (resp.status === 200 && cIdx === 0) {
            // Serveren returnerte hele filen i ett svar – del opp i 4 MB-blokker lokalt
            const fullBuf = await resp.arrayBuffer();
            fp.actual_size_bytes = fullBuf.byteLength;
            fp.total_chunks = Math.max(1, Math.ceil(fullBuf.byteLength / CHUNK_BYTES));
            for (let k = 0; k < fp.total_chunks; k += 1) {
              const s = k * CHUNK_BYTES;
              const e = Math.min(fullBuf.byteLength, s + CHUNK_BYTES);
              await idbPut("audio_chunks", fullBuf.slice(s, e), `${bookUid}::${fp.file_index}::${k}`);
              fp.downloaded_chunks = k + 1;
            }
            await persistBookRecord("downloading");
            break;
          }

          const cr = resp.headers.get("Content-Range") || "";
          const crMatch = /\/(\d+)\s*$/.exec(cr);
          if (crMatch) {
            const realTotal = parseInt(crMatch[1], 10);
            if (realTotal > 0) {
              fp.actual_size_bytes = realTotal;
              fp.total_chunks = Math.max(1, Math.ceil(realTotal / CHUNK_BYTES));
            }
          }

          const chunkBuf = await resp.arrayBuffer();
          if (!chunkBuf || chunkBuf.byteLength === 0) {
            fp.total_chunks = Math.max(1, cIdx);
            break;
          }

          await idbPut("audio_chunks", chunkBuf, chunkKey);
          fp.downloaded_chunks = Math.max(fp.downloaded_chunks, cIdx + 1);

          if (!fp.total_chunks && chunkBuf.byteLength < CHUNK_BYTES) {
            fp.actual_size_bytes = byteStart + chunkBuf.byteLength;
            fp.total_chunks = cIdx + 1;
          }

          await persistBookRecord("downloading");
          cIdx += 1;
          if (fp.total_chunks > 0 && cIdx >= fp.total_chunks) {
            break;
          }
        }
      }

      await persistBookRecord("ready");
    } catch (err) {
      const prev = await idbGet("books", bookUid).catch(() => null);
      const nextState = dlHandle.pausedByUser || err?.name === "AbortError" ? "paused" : "error";
      if (prev) {
        prev.state = nextState;
        await idbPut("books", prev).catch(() => {});
      }
      emitChange("download", {
        book_uid: bookUid,
        state: nextState,
        error: nextState === "error" ? (err?.message || "Nedlastingsfeil") : "",
      });
      if (nextState === "error") throw err;
    } finally {
      activeDownloads.delete(bookUid);
    }
  }

  // =========================================================================
  // Lokal enhetsavspiller (<audio id="offline-ab-audio"> + MediaSession)
  // =========================================================================
  const player = {
    active: false,
    playing: false,
    usingOfflineMedia: false,
    profileSlug: "felles",
    profileName: "Felles",
    book: null,
    fileIndex: 0,
    bookPositionSec: 0,
    playbackSpeed: 1.0,
    volume: 85,
    muted: false,
    sleepMode: "off", // off | timer | end_of_chapter
    sleepUntilTs: 0,
    sleepTargetChapterIdx: -1,
    preFadeVolume: 1.0,
    lastPersistTs: 0,
  };

  function getAudioEl() {
    return document.getElementById("offline-ab-audio");
  }

  function resolveChapterAt(book, posSec) {
    const chaps = Array.isArray(book?.chapters) ? book.chapters : [];
    if (!chaps.length) {
      return { index: 0, title: book?.title || "Kapittel 1", start_sec: 0, end_sec: Number(book?.duration_sec || 1) };
    }
    const p = Math.max(0, Number(posSec) || 0);
    for (let i = 0; i < chaps.length; i += 1) {
      const ch = chaps[i];
      if (p >= Number(ch.start_sec || 0) && p < Number(ch.end_sec || 0)) {
        return ch;
      }
    }
    return p >= Number(chaps[chaps.length - 1].start_sec || 0) ? chaps[chaps.length - 1] : chaps[0];
  }

  function resolveFileAt(book, posSec) {
    const files = Array.isArray(book?.files) ? book.files : [];
    if (!files.length) {
      return { file: { file_index: 0, start_sec: 0, end_sec: Number(book?.duration_sec || 1) }, offsetSec: Math.max(0, posSec) };
    }
    const dur = Math.max(1, Number(book?.duration_sec || 1));
    const clamped = Math.max(0, Math.min(dur - 0.5, Number(posSec) || 0));
    let chosen = files[files.length - 1];
    for (let i = 0; i < files.length; i += 1) {
      const fe = files[i];
      if (clamped >= Number(fe.start_sec || 0) && clamped < Number(fe.end_sec || dur)) {
        chosen = fe;
        break;
      }
    }
    const offsetSec = Math.max(0, clamped - Number(chosen.start_sec || 0));
    return { file: chosen, offsetSec };
  }

  function buildMediaUrl(bookUid, fileObjOrIdx, useOffline, forceAac = false) {
    const fileIdx = typeof fileObjOrIdx === "object" && fileObjOrIdx !== null
      ? Number(fileObjOrIdx.file_index || 0)
      : Number(fileObjOrIdx || 0);
    if (useOffline) {
      return `/offline-media/audiobooks/${encodeURIComponent(bookUid)}/${fileIdx}`;
    }
    const wantAac = Boolean(
      forceAac ||
      (typeof fileObjOrIdx === "object" && fileObjOrIdx !== null && fileObjOrIdx.needs_ios_aac && !canPlayOpusNatively())
    );
    return `/api/player/audiobooks/${encodeURIComponent(bookUid)}/file/${fileIdx}${wantAac ? "?transcode=aac" : ""}`;
  }

  function applyAudioSpeed(audioEl, spd) {
    if (!audioEl) return;
    const clamped = Math.max(0.75, Math.min(2.0, Number(spd) || 1.0));
    try {
      if ("preservesPitch" in audioEl) audioEl.preservesPitch = true;
      if ("webkitPreservesPitch" in audioEl) audioEl.webkitPreservesPitch = true;
      if ("mozPreservesPitch" in audioEl) audioEl.mozPreservesPitch = true;
      audioEl.defaultPlaybackRate = clamped;
      audioEl.playbackRate = clamped;
    } catch (_e) {}
  }

  function syncLocalMediaSession() {
    if (!("mediaSession" in navigator) || !player.active || !player.book) return;
    try {
      navigator.mediaSession.playbackState = player.playing ? "playing" : "paused";
      const ch = resolveChapterAt(player.book, player.bookPositionSec);
      const artUrl = player.usingOfflineMedia
        ? `/offline-media/covers/${encodeURIComponent(player.book.book_uid)}`
        : (player.book.cover_url || "/static/icons/icon-512.png?v=7.9");
      if (typeof MediaMetadata !== "undefined") {
        navigator.mediaSession.metadata = new MediaMetadata({
          title: player.book.title || "Lydbok",
          artist: player.book.author || "Midio Lydbok",
          album: ch.title || "",
          artwork: [{ src: artUrl, sizes: "512x512", type: "image/jpeg" }],
        });
      }
      navigator.mediaSession.setActionHandler("play", () => resumeLocal());
      navigator.mediaSession.setActionHandler("pause", () => pauseLocal());
      navigator.mediaSession.setActionHandler("stop", () => pauseLocal());
      navigator.mediaSession.setActionHandler("seekbackward", (d) => seekRelativeLocal(-(d?.seekOffset || 15)));
      navigator.mediaSession.setActionHandler("seekforward", (d) => seekRelativeLocal(d?.seekOffset || 30));
      navigator.mediaSession.setActionHandler("seekto", (d) => {
        if (d && typeof d.seekTime === "number") seekAbsoluteLocal(d.seekTime);
      });
      navigator.mediaSession.setActionHandler("previoustrack", () => stepChapterLocal(-1));
      navigator.mediaSession.setActionHandler("nexttrack", () => stepChapterLocal(1));
      if (typeof navigator.mediaSession.setPositionState === "function") {
        const dur = Math.max(1, Number(player.book.duration_sec || 1));
        navigator.mediaSession.setPositionState({
          duration: dur,
          playbackRate: player.playbackSpeed,
          position: Math.min(dur, Math.max(0, player.bookPositionSec)),
        });
      }
    } catch (_e) {}
  }

  async function persistCurrentLocalState(markPaused = false) {
    if (!player.book) return;
    const ch = resolveChapterAt(player.book, player.bookPositionSec);
    await saveLocalProgress(player.profileSlug, player.book, {
      book_position_sec: Math.round(player.bookPositionSec),
      book_duration_sec: Number(player.book.duration_sec || 0),
      chapter_index: Number(ch.index || 0),
      chapter_title: String(ch.title || ""),
      playback_speed: player.playbackSpeed,
      mark_paused: markPaused,
      dirty: true,
    });
    player.lastPersistTs = Date.now();
    emitChange("progress", { book_uid: player.book.book_uid, position_sec: Math.round(player.bookPositionSec) });
  }

  async function loadFileAndSeek(fileObj, offsetSec, autoPlay = true, forceAacFallback = false) {
    const audioEl = getAudioEl();
    if (!audioEl || !player.book) return;
    const nextFileIdx = Number(fileObj.file_index || 0);
    const nextSrc = buildMediaUrl(player.book.book_uid, fileObj, player.usingOfflineMedia, forceAacFallback);
    player.fileIndex = nextFileIdx;

    const currentPath = audioEl.getAttribute("data-midio-src") || "";
    let mediaLoadFailed = false;
    if (currentPath !== nextSrc) {
      audioEl.setAttribute("data-midio-src", nextSrc);
      audioEl.src = nextSrc;
      audioEl.load();
      await new Promise((resolve) => {
        let done = false;
        const onLoaded = () => finish(false);
        const onError = () => finish(true);
        const finish = (errored) => {
          if (done) return;
          done = true;
          mediaLoadFailed = Boolean(errored || audioEl.error);
          audioEl.removeEventListener("loadedmetadata", onLoaded);
          audioEl.removeEventListener("canplay", onLoaded);
          audioEl.removeEventListener("error", onError);
          resolve();
        };
        audioEl.addEventListener("loadedmetadata", onLoaded);
        audioEl.addEventListener("canplay", onLoaded);
        audioEl.addEventListener("error", onError);
        setTimeout(() => finish(false), 3500);
      });
    }

    if (mediaLoadFailed || audioEl.error) {
      audioEl.removeAttribute("data-midio-src");
      if (!player.usingOfflineMedia && !forceAacFallback && !nextSrc.includes("transcode=aac")) {
        // Sjekk om serveren returnerte feilmelding (f.eks. 404), ellers prøv automatisk AAC-konvertering for Safari/iOS
        try {
          const probeResp = await fetch(nextSrc, { method: "GET", headers: { Range: "bytes=0-15" }, credentials: "same-origin" });
          if (!probeResp.ok) {
            const errJson = await probeResp.json().catch(() => null);
            throw new Error((errJson && errJson.error) || `Lydfilen kunne ikke hentes (HTTP ${probeResp.status}).`);
          }
        } catch (probeErr) {
          if (probeErr && probeErr.message && !probeErr.message.includes("Failed to fetch")) {
            throw probeErr;
          }
        }
        return loadFileAndSeek(fileObj, offsetSec, autoPlay, true);
      }
      throw new Error("Kunne ikke spille av lydfilen direkte i nettleseren på denne enheten.");
    }

    try {
      audioEl.currentTime = Math.max(0, Number(offsetSec) || 0);
    } catch (_e) {}
    applyAudioSpeed(audioEl, player.playbackSpeed);
    audioEl.muted = player.muted;
    audioEl.volume = Math.max(0, Math.min(1, player.volume / 100));

    if (autoPlay) {
      try {
        await audioEl.play();
      } catch (playErr) {
        if (
          !player.usingOfflineMedia &&
          !forceAacFallback &&
          !nextSrc.includes("transcode=aac") &&
          playErr &&
          (playErr.name === "NotSupportedError" || String(playErr.message || "").toLowerCase().includes("not supported"))
        ) {
          audioEl.removeAttribute("data-midio-src");
          return loadFileAndSeek(fileObj, offsetSec, autoPlay, true);
        }
        throw playErr;
      }
      player.playing = true;
    }
    syncLocalMediaSession();
    emitChange("status", getSyntheticStatus());
  }

  async function playBookLocally(bookUid, { profileSlug = "felles", profileName = "Felles", startSec = null, chapterIndex = null, speed = null, smartRewind = true } = {}) {
    const audioEl = getAudioEl();
    if (!audioEl) throw new Error("Lokal lydavspiller er ikke klar.");

    let offDetail = await getOfflineBookDetail(bookUid, profileSlug);
    let useOffline = Boolean(offDetail && offDetail.book && offDetail.book.is_downloaded);
    let bookData = offDetail ? offDetail.book : null;

    if (!useOffline) {
      // Hjemme på Wi-Fi uten ferdig nedlasting -> strøm direkte til denne enheten fra serveren
      const resp = await fetch(
        `/api/player/audiobooks/${encodeURIComponent(bookUid)}?profile=${encodeURIComponent(profileSlug)}`,
        { credentials: "same-origin" }
      );
      const data = await resp.json();
      if (!resp.ok || !data || !data.ok || !data.book) {
        throw new Error((data && data.error) || "Lydboken er ikke lastet ned for frakoblet bruk ennå.");
      }
      bookData = data.book;
    }

    const lp = await getLocalProgress(profileSlug, bookUid);
    const pr = lp && (!bookData.progress || Number(lp.updated_epoch || 0) >= Number(bookData.progress.updated_epoch || 0))
      ? lp
      : bookData.progress;

    let targetPos = 0;
    let rewindApplied = 0;
    if (chapterIndex !== null && chapterIndex !== undefined && Array.isArray(bookData.chapters) && bookData.chapters[chapterIndex]) {
      targetPos = Number(bookData.chapters[chapterIndex].start_sec || 0);
    } else if (startSec !== null && startSec !== undefined) {
      targetPos = Math.max(0, Number(startSec) || 0);
    } else if (pr && !pr.completed && Number(pr.book_position_sec || 0) > 0) {
      const saved = Number(pr.book_position_sec || 0);
      const pausedEpoch = Number(pr.last_paused_epoch || pr.updated_epoch || 0);
      if (smartRewind && pausedEpoch > 0) {
        rewindApplied = computeSmartRewindSec(Date.now() / 1000 - pausedEpoch);
      }
      targetPos = Math.max(0, saved - rewindApplied);
    }

    const chosenSpd = Math.max(0.75, Math.min(2.0, Number(speed || pr?.playback_speed || 1.0)));

    player.active = true;
    player.usingOfflineMedia = useOffline;
    player.profileSlug = profileSlug;
    player.profileName = profileName;
    player.book = bookData;
    player.bookPositionSec = targetPos;
    player.playbackSpeed = chosenSpd;
    player.sleepMode = "off";
    player.sleepUntilTs = 0;
    player.sleepTargetChapterIdx = -1;

    const { file, offsetSec } = resolveFileAt(bookData, targetPos);
    await loadFileAndSeek(file, offsetSec, true);
    await persistCurrentLocalState(false);
    return { ok: true, smart_rewind_sec: rewindApplied, status: getSyntheticStatus() };
  }

  async function pauseLocal() {
    const audioEl = getAudioEl();
    if (audioEl && !audioEl.paused) {
      audioEl.pause();
    }
    player.playing = false;
    await persistCurrentLocalState(true);
    syncLocalMediaSession();
    emitChange("status", getSyntheticStatus());
  }

  async function resumeLocal() {
    const audioEl = getAudioEl();
    if (!player.active || !audioEl) return;
    applyAudioSpeed(audioEl, player.playbackSpeed);
    await audioEl.play();
    player.playing = true;
    syncLocalMediaSession();
    emitChange("status", getSyntheticStatus());
  }

  async function stopLocal() {
    const audioEl = getAudioEl();
    if (player.active) {
      await persistCurrentLocalState(true);
    }
    if (audioEl) {
      try {
        audioEl.pause();
      } catch (_e) {}
    }
    player.playing = false;
    player.active = false;
    player.sleepMode = "off";
    player.sleepUntilTs = 0;
    syncLocalMediaSession();
    emitChange("status", getSyntheticStatus());
  }

  async function seekAbsoluteLocal(posSec) {
    if (!player.active || !player.book) return;
    const dur = Math.max(1, Number(player.book.duration_sec || 1));
    const target = Math.max(0, Math.min(dur - 0.5, Number(posSec) || 0));
    player.bookPositionSec = target;
    const { file, offsetSec } = resolveFileAt(player.book, target);
    await loadFileAndSeek(file, offsetSec, player.playing);
    await persistCurrentLocalState(false);
  }

  async function seekRelativeLocal(deltaSec) {
    if (!player.active) return;
    await seekAbsoluteLocal(player.bookPositionSec + (Number(deltaSec) || 0));
  }

  async function stepChapterLocal(deltaOrObj) {
    if (!player.active || !player.book) return;
    const chaps = Array.isArray(player.book.chapters) ? player.book.chapters : [];
    if (!chaps.length) return;
    const curCh = resolveChapterAt(player.book, player.bookPositionSec);
    let nextIdx = Number(curCh.index || 0);
    if (typeof deltaOrObj === "object" && deltaOrObj !== null && deltaOrObj.chapter_index !== undefined) {
      nextIdx = Number(deltaOrObj.chapter_index);
    } else {
      const delta = Number(deltaOrObj) || 1;
      if (delta < 0 && player.bookPositionSec - Number(curCh.start_sec || 0) > 8) {
        nextIdx = Number(curCh.index || 0);
      } else {
        nextIdx = Number(curCh.index || 0) + delta;
      }
    }
    nextIdx = Math.max(0, Math.min(chaps.length - 1, nextIdx));
    await seekAbsoluteLocal(Number(chaps[nextIdx].start_sec || 0));
  }

  async function setSpeedLocal(speed) {
    const spd = Math.max(0.75, Math.min(2.0, Math.round((Number(speed) || 1.0) * 100) / 100));
    player.playbackSpeed = spd;
    applyAudioSpeed(getAudioEl(), spd);
    if (player.active) {
      await persistCurrentLocalState(false);
      syncLocalMediaSession();
      emitChange("status", getSyntheticStatus());
    }
    return spd;
  }

  function setLocalVolume(vol, muted = null) {
    if (vol !== null && vol !== undefined) {
      player.volume = Math.max(0, Math.min(100, Math.round(Number(vol))));
    }
    if (muted !== null && muted !== undefined) {
      player.muted = Boolean(muted);
    }
    const audioEl = getAudioEl();
    if (audioEl) {
      audioEl.volume = player.volume / 100;
      audioEl.muted = player.muted;
    }
    emitChange("status", getSyntheticStatus());
  }

  async function setSleepTimerLocal({ mode = "", minutes = 0 } = {}) {
    const audioEl = getAudioEl();
    if (audioEl) audioEl.volume = player.volume / 100;
    if (mode === "end_of_chapter" && player.active && player.book) {
      const curCh = resolveChapterAt(player.book, player.bookPositionSec);
      player.sleepMode = "end_of_chapter";
      player.sleepTargetChapterIdx = Number(curCh.index || 0);
      player.sleepUntilTs = 0;
      await addLocalBookmark(player.profileSlug, {
        book_uid: player.book.book_uid,
        book_position_sec: player.bookPositionSec,
        chapter_index: curCh.index,
        chapter_title: curCh.title,
        note: "🌙 Startet sovetimer (ved kapittelslutt)",
        kind: "sleep_guard",
      });
    } else if (Number(minutes) > 0) {
      player.sleepMode = "timer";
      player.sleepUntilTs = Date.now() / 1000 + Number(minutes) * 60;
      player.sleepTargetChapterIdx = -1;
      if (player.active && player.book) {
        const curCh = resolveChapterAt(player.book, player.bookPositionSec);
        await addLocalBookmark(player.profileSlug, {
          book_uid: player.book.book_uid,
          book_position_sec: player.bookPositionSec,
          chapter_index: curCh.index,
          chapter_title: curCh.title,
          note: `🌙 Startet sovetimer (${minutes} min)`,
          kind: "sleep_guard",
        });
      }
    } else {
      player.sleepMode = "off";
      player.sleepUntilTs = 0;
      player.sleepTargetChapterIdx = -1;
    }
    emitChange("status", getSyntheticStatus());
  }

  function computeSleepRemainingSec() {
    if (!player.active || !player.playing) return 0;
    if (player.sleepMode === "timer" && player.sleepUntilTs > 0) {
      return Math.max(0, Math.round(player.sleepUntilTs - Date.now() / 1000));
    }
    if (player.sleepMode === "end_of_chapter" && player.book) {
      const ch = resolveChapterAt(player.book, player.bookPositionSec);
      const rawRem = Math.max(0, Number(ch.end_sec || 0) - player.bookPositionSec);
      return Math.round(rawRem / Math.max(0.5, player.playbackSpeed));
    }
    return 0;
  }

  function getSyntheticStatus() {
    const b = player.book;
    const ch = b ? resolveChapterAt(b, player.bookPositionSec) : null;
    const coverUrl = b
      ? (player.usingOfflineMedia ? `/offline-media/covers/${encodeURIComponent(b.book_uid)}` : (b.cover_url || ""))
      : "";

    return {
      playing: Boolean(player.active && player.playing),
      paused: Boolean(player.active && !player.playing),
      local_device_playback: Boolean(player.active),
      using_offline_storage: Boolean(player.usingOfflineMedia),
      source: player.active ? "audiobook" : "idle",
      volume: player.volume,
      muted: player.muted,
      media_position_sec: Math.round(player.bookPositionSec || 0),
      media_duration_sec: Math.round(Number(b?.duration_sec || 0)),
      sleep_mode: player.sleepMode,
      sleep_remaining_sec: computeSleepRemainingSec(),
      audiobook: player.active && b
        ? {
            book_uid: b.book_uid,
            profile_slug: player.profileSlug,
            profile_name: player.profileName,
            title: b.title,
            author: b.author,
            narrator: b.narrator || "",
            source_kind: b.source_kind || "local",
            cover_url: coverUrl,
            chapter_index: Number(ch?.index || 0),
            chapter_title: String(ch?.title || b.title),
            chapter_count: Number(b.chapter_count || (b.chapters || []).length || 1),
            book_position_sec: Math.round(player.bookPositionSec || 0),
            book_duration_sec: Math.round(Number(b.duration_sec || 0)),
            playback_speed: player.playbackSpeed,
          }
        : null,
      track: player.active && b
        ? {
            title: b.title,
            artist: b.author,
            album: String(ch?.title || ""),
            live_artwork_url: coverUrl,
            artwork_file: "",
          }
        : {},
    };
  }

  function bindAudioElementEvents() {
    const audioEl = getAudioEl();
    if (!audioEl || audioEl.dataset.midioBound === "1") return;
    audioEl.dataset.midioBound = "1";

    audioEl.addEventListener("timeupdate", () => {
      if (!player.active || !player.book) return;
      const files = Array.isArray(player.book.files) ? player.book.files : [];
      const fe = files.find((f) => Number(f.file_index) === player.fileIndex) || files[player.fileIndex] || { start_sec: 0 };
      player.bookPositionSec = Number(fe.start_sec || 0) + Math.max(0, audioEl.currentTime || 0);

      // Sovetimer: sjekk myk 20-sekunders nedtoning og stopp ved 0 eller kapittelovergang
      if (player.playing && player.sleepMode !== "off") {
        const curCh = resolveChapterAt(player.book, player.bookPositionSec);
        if (player.sleepMode === "end_of_chapter" && Number(curCh.index || 0) !== player.sleepTargetChapterIdx) {
          audioEl.volume = player.volume / 100;
          player.sleepMode = "off";
          pauseLocal();
          return;
        }
        const remSec = computeSleepRemainingSec();
        if (remSec <= 0 && player.sleepMode === "timer") {
          audioEl.volume = player.volume / 100;
          player.sleepMode = "off";
          pauseLocal();
          return;
        }
        if (remSec > 0 && remSec <= 20) {
          audioEl.volume = Math.max(0.03, (player.volume / 100) * (remSec / 20));
        }
      }

      if (Date.now() - player.lastPersistTs >= 5000) {
        persistCurrentLocalState(false);
      }
      syncLocalMediaSession();
      emitChange("status", getSyntheticStatus());
    });

    audioEl.addEventListener("ended", async () => {
      if (!player.active || !player.book) return;
      const files = Array.isArray(player.book.files) ? player.book.files : [];
      const nextPosIdx = files.findIndex((f) => Number(f.file_index) === player.fileIndex) + 1;
      if (nextPosIdx > 0 && nextPosIdx < files.length) {
        const nextFile = files[nextPosIdx];
        if (player.sleepMode === "end_of_chapter") {
          player.sleepMode = "off";
          player.bookPositionSec = Number(nextFile.start_sec || player.bookPositionSec);
          await pauseLocal();
          return;
        }
        player.bookPositionSec = Number(nextFile.start_sec || 0);
        await loadFileAndSeek(nextFile, 0, true);
        await persistCurrentLocalState(false);
      } else {
        // Hele lydboken er ferdighørt!
        player.bookPositionSec = Number(player.book.duration_sec || player.bookPositionSec);
        player.playing = false;
        const ch = resolveChapterAt(player.book, player.bookPositionSec);
        await saveLocalProgress(player.profileSlug, player.book, {
          book_position_sec: Math.round(player.bookPositionSec),
          book_duration_sec: Number(player.book.duration_sec || 0),
          chapter_index: Number(ch.index || 0),
          chapter_title: String(ch.title || ""),
          playback_speed: player.playbackSpeed,
          completed: true,
          mark_paused: true,
          dirty: true,
        });
        emitChange("status", getSyntheticStatus());
      }
    });

    audioEl.addEventListener("pause", () => {
      if (player.active && player.playing && !audioEl.ended) {
        player.playing = false;
        persistCurrentLocalState(true);
        emitChange("status", getSyntheticStatus());
      }
    });

    audioEl.addEventListener("play", () => {
      if (player.active) {
        player.playing = true;
        emitChange("status", getSyntheticStatus());
      }
    });
  }

  // =========================================================================
  // Automatisk Toveis Synkronisering tilbake til Midio når enheten når Wi-Fi
  // =========================================================================
  let syncInFlight = false;

  async function syncPendingWithServer(profileSlug = "felles") {
    if (syncInFlight) return { ok: false, skipped: true };
    if (typeof navigator.onLine === "boolean" && !navigator.onLine) return { ok: false, offline: true };
    syncInFlight = true;
    try {
      const [allProg, allBms] = await Promise.all([
        idbGetAll("local_progress").catch(() => []),
        idbGetAll("local_bookmarks").catch(() => []),
      ]);
      const pSlug = String(profileSlug || "felles");
      const dirtyProg = allProg.filter((p) => p.profile_slug === pSlug && p.dirty);
      const dirtyBms = allBms.filter((b) => b.profile_slug === pSlug && b.dirty);

      if (!dirtyProg.length && !dirtyBms.length) {
        return { ok: true, synced: 0 };
      }

      const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute("content") || "";
      const resp = await fetch("/api/player/audiobooks/offline-sync", {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": csrfToken,
        },
        body: JSON.stringify({
          profile: pSlug,
          progress: dirtyProg,
          bookmarks: dirtyBms,
        }),
      });
      if (!resp.ok) return { ok: false, status: resp.status };
      const data = await resp.json();
      if (!data || !data.ok) return { ok: false };

      for (const p of dirtyProg) {
        p.dirty = false;
        await idbPut("local_progress", p).catch(() => {});
      }
      for (const b of dirtyBms) {
        b.dirty = false;
        await idbPut("local_bookmarks", b).catch(() => {});
      }

      if (Array.isArray(data.server_progress)) {
        for (const sp of data.server_progress) {
          const cur = await getLocalProgress(pSlug, sp.book_uid);
          if (!cur || Number(sp.updated_epoch || 0) > Number(cur.updated_epoch || 0) + 1) {
            await saveLocalProgress(pSlug, { book_uid: sp.book_uid, title: sp.book_title, author: sp.author, duration_sec: sp.book_duration_sec }, {
              ...sp,
              dirty: false,
            });
          }
        }
      }

      emitChange("synced", { count: dirtyProg.length + dirtyBms.length });
      return { ok: true, synced: dirtyProg.length + dirtyBms.length };
    } catch (_e) {
      return { ok: false };
    } finally {
      syncInFlight = false;
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bindAudioElementEvents, { once: true });
  } else {
    bindAudioElementEvents();
  }

  window.MidioOfflineAb = {
    onStateChange,
    listOfflineBooks,
    getOfflineBookDetail,
    getStorageSummary,
    downloadBookForOffline,
    pauseDownload,
    isDownloading,
    deleteOfflineBook,
    addLocalBookmark,
    removeLocalBookmark,
    listLocalBookmarks,
    saveLocalProgress,
    getLocalProgress,
    syncPendingWithServer,
    // Lokal enhetsavspiller
    isActive: () => Boolean(player.active),
    isPlaying: () => Boolean(player.active && player.playing),
    getActiveBookUid: () => (player.active && player.book ? player.book.book_uid : ""),
    getCurrentPositionSec: () => Math.round(player.bookPositionSec || 0),
    getCurrentSpeed: () => player.playbackSpeed,
    getSyntheticStatus,
    playBookLocally,
    pauseLocal,
    resumeLocal,
    stopLocal,
    seekAbsoluteLocal,
    seekRelativeLocal,
    stepChapterLocal,
    setSpeedLocal,
    setLocalVolume,
    setSleepTimerLocal,
  };
})();

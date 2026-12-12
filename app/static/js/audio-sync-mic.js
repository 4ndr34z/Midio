/* Midio Akustisk Mikrofonsynk – 100 % lokal DSP (FFT Matched Filter + Hilbert-konvolutt + To-trinns løser) */
(function (root, factory) {
  if (typeof module === "object" && module.exports) {
    module.exports = factory();
  } else {
    root.MidioMicSync = factory();
  }
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  const DEFAULT_CHIRP_SPEC = {
    f0_hz: 900,
    f1_hz: 3600,
    duration_ms: 50,
    period_ms: 1200,
  };

  function nextPow2(n) {
    let p = 1;
    while (p < n) p <<= 1;
    return p;
  }

  /**
   * In-place iterativ Radix-2 Cooley-Tukey FFT.
   * @param {Float32Array|Float64Array} re
   * @param {Float32Array|Float64Array} im
   * @param {boolean} inverse
   */
  function fft(re, im, inverse) {
    const n = re.length;
    for (let i = 1, j = 0; i < n; i++) {
      let bit = n >> 1;
      for (; j & bit; bit >>= 1) {
        j ^= bit;
      }
      j ^= bit;
      if (i < j) {
        const tr = re[i];
        re[i] = re[j];
        re[j] = tr;
        const ti = im[i];
        im[i] = im[j];
        im[j] = ti;
      }
    }

    const sign = inverse ? 1 : -1;
    for (let len = 2; len <= n; len <<= 1) {
      const half = len >> 1;
      const ang = (sign * 2 * Math.PI) / len;
      const wLenRe = Math.cos(ang);
      const wLenIm = Math.sin(ang);
      for (let i = 0; i < n; i += len) {
        let wRe = 1.0;
        let wIm = 0.0;
        for (let j = 0; j < half; j++) {
          const uRe = re[i + j];
          const uIm = im[i + j];
          const vRe = re[i + j + half] * wRe - im[i + j + half] * wIm;
          const vIm = re[i + j + half] * wIm + im[i + j + half] * wRe;
          re[i + j] = uRe + vRe;
          im[i + j] = uIm + vIm;
          re[i + j + half] = uRe - vRe;
          im[i + j + half] = uIm - vIm;
          const nextWRe = wRe * wLenRe - wIm * wLenIm;
          wIm = wRe * wLenIm + wIm * wLenRe;
          wRe = nextWRe;
        }
      }
    }

    if (inverse) {
      const invN = 1.0 / n;
      for (let i = 0; i < n; i++) {
        re[i] *= invN;
        im[i] *= invN;
      }
    }
  }

  /**
   * Genererer Hann-vinduert lineær chirp som matcher hostd/backends/sync_calibrator.py.
   */
  function buildChirpReference(sampleRate, spec) {
    const cfg = Object.assign({}, DEFAULT_CHIRP_SPEC, spec || {});
    const count = Math.max(64, Math.round((sampleRate * cfg.duration_ms) / 1000));
    const out = new Float32Array(count);
    const durS = count / sampleRate;
    const sweepRate = (cfg.f1_hz - cfg.f0_hz) / durS;
    let energy = 0;
    for (let i = 0; i < count; i++) {
      const t = i / sampleRate;
      const win = 0.5 * (1 - Math.cos((2 * Math.PI * i) / (count - 1)));
      const phase = 2 * Math.PI * (cfg.f0_hz * t + 0.5 * sweepRate * t * t);
      const v = win * Math.sin(phase);
      out[i] = v;
      energy += v * v;
    }
    const norm = Math.sqrt(energy) || 1;
    for (let i = 0; i < count; i++) out[i] /= norm;
    return out;
  }

  function parabolicPeakOffset(yPrev, yMid, yNext) {
    const denom = yPrev - 2 * yMid + yNext;
    if (Math.abs(denom) < 1e-12) return 0;
    const delta = (0.5 * (yPrev - yNext)) / denom;
    return Math.max(-0.5, Math.min(0.5, delta));
  }

  function circularDist(a, b, period) {
    const d = Math.abs(a - b) % period;
    return Math.min(d, period - d);
  }

  function quickMedian(arr, step) {
    const sub = [];
    const inc = Math.max(1, step || 8);
    for (let i = 0; i < arr.length; i += inc) sub.push(arr[i]);
    sub.sort((a, b) => a - b);
    return sub.length ? sub[Math.floor(sub.length / 2)] : 0;
  }

  /**
   * Analyserer et PCM-opptak av repeterende chirps og finner avstanden (ms) mellom de to sterkeste
   * høyttaler-ankomstene via hybrid GCC-PHAT + Hilbert-konvolutt + periodisk folding.
   */
  function analyzeRecordingGap(samples, sampleRate, spec, options) {
    const cfg = Object.assign({}, DEFAULT_CHIRP_SPEC, spec || {});
    const opts = Object.assign(
      {
        minSepMs: 18,
        minSnrPrimary: 5.5,
        minSnrSecondary: 4.0,
        minPeakRatio: 0.13,
      },
      options || {}
    );

    if (!samples || samples.length < Math.round(sampleRate * 1.4)) {
      return { ok: false, reason: "too_short", gapMs: 0, snr1: 0, snr2: 0 };
    }

    const ref = buildChirpReference(sampleRate, cfg);
    const nFft = nextPow2(samples.length + ref.length);

    // Fjern DC-offset
    let mean = 0;
    for (let i = 0; i < samples.length; i++) mean += samples[i];
    mean /= samples.length;

    const xRe = new Float32Array(nFft);
    const xIm = new Float32Array(nFft);
    const hRe = new Float32Array(nFft);
    const hIm = new Float32Array(nFft);
    for (let i = 0; i < samples.length; i++) xRe[i] = samples[i] - mean;
    for (let i = 0; i < ref.length; i++) hRe[i] = ref[i];

    fft(xRe, xIm, false);
    fft(hRe, hIm, false);

    // Båndpass + mild PHAT-bleking (p=0.35) + Hilbert analytisk signal (kun positive frekvenser)
    const minBin = Math.max(1, Math.floor(((cfg.f0_hz - 180) * nFft) / sampleRate));
    const maxBin = Math.min((nFft >> 1) - 1, Math.ceil(((cfg.f1_hz + 350) * nFft) / sampleRate));
    const rRe = new Float32Array(nFft);
    const rIm = new Float32Array(nFft);

    // Finn referanseskala for stabil regulering epsilon
    let maxMag = 0;
    for (let k = minBin; k <= maxBin; k++) {
      const cr = xRe[k] * hRe[k] + xIm[k] * hIm[k];
      const ci = xIm[k] * hRe[k] - xRe[k] * hIm[k];
      const m = Math.hypot(cr, ci);
      if (m > maxMag) maxMag = m;
    }
    const eps = maxMag * 1e-4 + 1e-12;

    for (let k = minBin; k <= maxBin; k++) {
      const cr = xRe[k] * hRe[k] + xIm[k] * hIm[k];
      const ci = xIm[k] * hRe[k] - xRe[k] * hIm[k];
      const mag = Math.hypot(cr, ci);
      const weight = 2.0 / Math.pow(mag + eps, 0.35);
      rRe[k] = cr * weight;
      rIm[k] = ci * weight;
    }

    fft(rRe, rIm, true);

    // Beregn konvolutt over gyldig opptakslengde (kutt siste 100 ms kant-artefakt)
    const validLen = Math.max(1, samples.length - ref.length);
    const env = new Float32Array(validLen);
    for (let i = 0; i < validLen; i++) {
      env[i] = Math.hypot(rRe[i], rIm[i]);
    }

    // Periodisk folding modulo period_ms (gjennomsnitt over alle pulser i opptaket)
    const periodFloat = (sampleRate * cfg.period_ms) / 1000.0;
    const periodLen = Math.round(periodFloat);
    const folded = new Float32Array(periodLen);
    const counts = new Float32Array(periodLen);

    // Hopp over første 60 ms av opptaket (unngå start-transient ved opptaksstart)
    const startSample = Math.min(Math.round(sampleRate * 0.06), Math.floor(validLen * 0.1));
    for (let i = startSample; i < validLen; i++) {
      const pos = i % periodFloat;
      const idx = Math.floor(pos) % periodLen;
      folded[idx] += env[i];
      counts[idx] += 1;
    }
    for (let i = 0; i < periodLen; i++) {
      if (counts[i] > 0) folded[i] /= counts[i];
    }

    // Lett 0,8 ms glatting av konvolutt for å dempe mikro-jitter uten å smøre ut toppen
    const smoothRad = Math.max(1, Math.round((sampleRate * 0.0004)));
    const smooth = new Float32Array(periodLen);
    const winLen = 2 * smoothRad + 1;
    for (let i = 0; i < periodLen; i++) {
      let s = 0;
      for (let d = -smoothRad; d <= smoothRad; d++) {
        s += folded[(i + d + periodLen) % periodLen];
      }
      smooth[i] = s / winLen;
    }

    const noiseFloor = quickMedian(smooth, 12) + 1e-12;

    // Finn Topp 1
    let idx1 = 0;
    let val1 = -1;
    for (let i = 0; i < periodLen; i++) {
      if (smooth[i] > val1) {
        val1 = smooth[i];
        idx1 = i;
      }
    }
    const snr1 = val1 / noiseFloor;
    if (snr1 < opts.minSnrPrimary) {
      return {
        ok: false,
        reason: "no_signal",
        singlePeak: false,
        gapMs: 0,
        snr1: Number(snr1.toFixed(1)),
        snr2: 0,
        peakRatio: 0,
      };
    }

    const frac1 = parabolicPeakOffset(
      smooth[(idx1 - 1 + periodLen) % periodLen],
      smooth[idx1],
      smooth[(idx1 + 1) % periodLen]
    );
    const exact1 = (idx1 + frac1 + periodLen) % periodLen;

    // Finn Topp 2 utenfor minSepMs fra Topp 1
    const guardSamples = Math.round((sampleRate * opts.minSepMs) / 1000.0);
    let idx2 = -1;
    let val2 = -1;
    for (let i = 0; i < periodLen; i++) {
      if (circularDist(i, idx1, periodLen) < guardSamples) continue;
      if (smooth[i] > val2) {
        val2 = smooth[i];
        idx2 = i;
      }
    }

    const snr2 = idx2 >= 0 ? val2 / noiseFloor : 0;
    const peakRatio = val1 > 0 && idx2 >= 0 ? val2 / val1 : 0;

    if (idx2 >= 0 && snr2 >= opts.minSnrSecondary && peakRatio >= opts.minPeakRatio) {
      const frac2 = parabolicPeakOffset(
        smooth[(idx2 - 1 + periodLen) % periodLen],
        smooth[idx2],
        smooth[(idx2 + 1) % periodLen]
      );
      const exact2 = (idx2 + frac2 + periodLen) % periodLen;
      const distSamples = circularDist(exact1, exact2, periodFloat);
      const gapMs = (distSamples * 1000.0) / sampleRate;
      return {
        ok: true,
        singlePeak: false,
        gapMs: Number(gapMs.toFixed(2)),
        snr1: Number(snr1.toFixed(1)),
        snr2: Number(snr2.toFixed(1)),
        peakRatio: Number(peakRatio.toFixed(3)),
      };
    }

    return {
      ok: true,
      singlePeak: true,
      gapMs: 0,
      snr1: Number(snr1.toFixed(1)),
      snr2: Number(snr2.toFixed(1)),
      peakRatio: Number(peakRatio.toFixed(3)),
    };
  }

  function solveSubset(subset, minD, maxD, periodMs, singleTolMs, anchorMs) {
    const candLists = subset.map((m) => {
      if (m.singlePeak) {
        return [{ val: m.delayMs, isSingle: true, wrapped: false }];
      }
      const list = [
        { val: m.delayMs - m.gapMs, isSingle: false, wrapped: false },
        { val: m.delayMs + m.gapMs, isSingle: false, wrapped: false },
      ];
      // Håndter periodisk wrap-around dersom faktisk avstand > periodMs / 2 (kun når gapMs > 35 % av perioden)
      if (periodMs > 0 && m.gapMs > periodMs * 0.35) {
        const altGap = periodMs - m.gapMs;
        list.push({ val: m.delayMs - altGap, isSingle: false, wrapped: true });
        list.push({ val: m.delayMs + altGap, isSingle: false, wrapped: true });
      }
      return list;
    });

    let bestCombo = null;
    let bestScore = Infinity;
    let bestResidual = Infinity;

    function search(idx, picked) {
      if (idx === candLists.length) {
        const precise = picked.filter((p) => !p.isSingle);
        const pool = precise.length ? precise : picked;
        const avg = pool.reduce((a, p) => a + p.val, 0) / pool.length;

        // For singlePeak (avstand < minSepMs) er enhver løsning innen ±singleTolMs konsistent
        let maxDev = 0;
        for (let i = 0; i < picked.length; i++) {
          const p = picked[i];
          const rawDev = Math.abs(p.val - avg);
          const effDev = p.isSingle ? Math.max(0, rawDev - singleTolMs) : rawDev;
          if (effDev > maxDev) maxDev = effDev;
        }
        const spread = maxDev * 2;
        let penalty = 0;
        if (avg < minD) penalty += (minD - avg) * 3;
        if (avg > maxD) penalty += (avg - maxD) * 3;
        const wrapPen = picked.reduce((a, p) => a + (p.wrapped ? 1.5 : 0), 0);
        const anchorPen = typeof anchorMs === "number" ? Math.abs(avg - anchorMs) * 0.002 : 0;
        const score = spread + penalty + wrapPen + anchorPen;
        if (score < bestScore) {
          bestScore = score;
          bestResidual = spread;
          bestCombo = picked.slice();
        }
        return;
      }
      for (let i = 0; i < candLists[idx].length; i++) {
        picked.push(candLists[idx][i]);
        search(idx + 1, picked);
        picked.pop();
      }
    }

    search(0, []);
    if (!bestCombo) return null;
    const precise = bestCombo.filter((p) => !p.isSingle);
    const pool = precise.length ? precise : bestCombo;
    const meanVal = pool.reduce((a, p) => a + p.val, 0) / pool.length;
    return {
      meanVal,
      clamped: Math.max(minD, Math.min(maxD, Math.round(meanVal))),
      residualMs: Number(bestResidual.toFixed(1)),
      preciseCount: precise.length,
    };
  }

  /**
   * Løser for optimal forsinkelse D* (ms) gitt 2 eller flere målinger { delayMs, gapMs, singlePeak }.
   * Håndterer fortegn, periodisk wrap-around, 2-av-3 outlier-avvisning og avdekker kun én hørbar høyttaler.
   */
  function solveOptimalDelay(measurements, bounds, spec) {
    const valid = (measurements || []).filter((m) => m && m.ok);
    if (valid.length < 2) {
      return { ok: false, reason: "insufficient_measurements" };
    }

    const twoPeakCount = valid.filter((m) => !m.singlePeak).length;
    if (twoPeakCount === 0) {
      // Hvis alle målinger på ulike forsinkelser ga én topp, hører mikrofonen bare én høyttaler!
      const delays = valid.map((m) => m.delayMs);
      const span = Math.max.apply(null, delays) - Math.min.apply(null, delays);
      if (span >= 70) {
        return { ok: false, reason: "only_one_speaker" };
      }
      return {
        ok: true,
        optimalDelayMs: Math.round(delays.reduce((a, b) => a + b, 0) / delays.length),
        residualMs: 0,
      };
    }

    const minD = bounds && typeof bounds.min === "number" ? bounds.min : -400;
    const maxD = bounds && typeof bounds.max === "number" ? bounds.max : 2000;
    const anchorMs = bounds && typeof bounds.anchorMs === "number" ? bounds.anchorMs : null;
    const periodMs = spec && typeof spec.period_ms === "number" ? spec.period_ms : DEFAULT_CHIRP_SPEC.period_ms;
    const singleTolMs = 18;

    const full = solveSubset(valid, minD, maxD, periodMs, singleTolMs, anchorMs);
    if (!full) {
      return { ok: false, reason: "no_solution" };
    }

    if (full.residualMs <= 35) {
      return {
        ok: true,
        reason: "ok",
        optimalDelayMs: full.clamped,
        rawOptimalMs: Number(full.meanVal.toFixed(1)),
        residualMs: full.residualMs,
        droppedOutlier: false,
      };
    }

    // Robust 2-av-3 konsensus: hvis én måling (typisk oppstart/støy) var en outlier, men to godt
    // separerte målinger stemmer overens innen <= 22 ms, bruk konsensus-paret (verifiseres rett etterpå!).
    if (valid.length >= 3) {
      let bestPairSol = null;
      let bestPairRank = Infinity;
      for (let i = 0; i < valid.length; i++) {
        for (let j = i + 1; j < valid.length; j++) {
          const a = valid[i];
          const b = valid[j];
          if (Math.abs(a.delayMs - b.delayMs) < 60) continue;
          if (a.singlePeak && b.singlePeak) continue;
          const sub = solveSubset([a, b], minD, maxD, periodMs, singleTolMs, anchorMs);
          if (!sub || sub.residualMs > 22 || sub.preciseCount < 1) continue;
          // Foretrekk lavest spredning, to-topps-par og senere målinger (etter full oppvarming)
          const rank = sub.residualMs - (sub.preciseCount >= 2 ? 4 : 0) - (i + j) * 0.5;
          if (rank < bestPairRank) {
            bestPairRank = rank;
            bestPairSol = sub;
          }
        }
      }
      if (bestPairSol) {
        return {
          ok: true,
          reason: "ok",
          optimalDelayMs: bestPairSol.clamped,
          rawOptimalMs: Number(bestPairSol.meanVal.toFixed(1)),
          residualMs: bestPairSol.residualMs,
          droppedOutlier: true,
        };
      }
    }

    return {
      ok: false,
      reason: "inconsistent",
      optimalDelayMs: full.clamped,
      rawOptimalMs: Number(full.meanVal.toFixed(1)),
      residualMs: full.residualMs,
      droppedOutlier: false,
    };
  }

  /**
   * Velger 3 godt separerte, symmetriske test-forsinkelser rundt baseDelayMs (unngår >500 ms wrap-around).
   */
  function pickCalibrationOffsets(baseDelayMs, reference) {
    const minD = reference === "airplay" ? 0 : -350;
    const maxD = reference === "airplay" ? 1850 : 1400;
    const base = Math.max(minD, Math.min(maxD, Math.round(baseDelayMs || 0)));

    let d1;
    let d2;
    let d3;
    if (base + 180 <= maxD && base - 140 >= minD) {
      d1 = base + 180;
      d2 = base - 140;
      d3 = base + 40;
    } else if (base + 320 <= maxD) {
      d1 = base + 140;
      d2 = base + 320;
      d3 = Math.max(minD, base);
    } else {
      d1 = Math.max(minD, base - 140);
      d2 = Math.max(minD, base - 320);
      d3 = Math.min(maxD, base);
    }
    return [d1, d2, d3];
  }

  /**
   * Beregner logaritmisk nivå (0..100 %) ut fra dBFS på forsterket PCM-buffer,
   * tilpasset korte 50 ms kalibrerings-chirps og rå iOS-mikrofon med stort headroom.
   */
  function computeSignalLevel(samples, appliedGain) {
    if (!samples || !samples.length) {
      return { pct: 0, rms: 0, peak: 0, db: -120, clipping: false };
    }
    let sumSq = 0;
    let peak = 0;
    for (let i = 0; i < samples.length; i++) {
      const v = samples[i];
      sumSq += v * v;
      const av = Math.abs(v);
      if (av > peak) peak = av;
    }
    const rms = Math.sqrt(sumSq / samples.length);
    const gain = Math.max(1, Number(appliedGain) || 1);
    const rawPeak = peak / gain;
    const eff = Math.max(rms * 1.4, peak * 0.65);
    const db = 20 * Math.log10(Math.max(eff, 1e-6));
    const pct = Math.max(0, Math.min(100, Math.round(((db + 54) / 48) * 100)));
    return {
      pct,
      rms,
      peak,
      db: Number(db.toFixed(1)),
      clipping: rawPeak >= 0.96,
    };
  }

  /**
   * Tar opp rå mono-PCM fra aktiv mikrofon (eller GainNode) i durationMs og melder løpende nivå (0..100).
   */
  function recordMicrophoneChunk(audioCtx, mediaSource, durationMs, onLevel, abortSignal, options) {
    return new Promise((resolve, reject) => {
      const sampleRate = audioCtx.sampleRate || 48000;
      const targetSamples = Math.round((sampleRate * durationMs) / 1000);
      const chunks = [];
      let collected = 0;
      let finished = false;
      const appliedGain = options && typeof options.appliedGain === "number" ? options.appliedGain : 1;

      const bufSize = 2048;
      const processor = audioCtx.createScriptProcessor(bufSize, 1, 1);
      // Silent gain node slik at ScriptProcessor kjører i Safari/iOS uten å sende mikrofonlyd til mobilhøyttaler!
      const zeroGain = audioCtx.createGain();
      zeroGain.gain.value = 0;

      const cleanup = () => {
        try {
          mediaSource.disconnect(processor);
        } catch (_) {}
        try {
          processor.disconnect();
        } catch (_) {}
        try {
          zeroGain.disconnect();
        } catch (_) {}
      };

      const onAbort = () => {
        if (finished) return;
        finished = true;
        cleanup();
        reject(new Error("ABORTED"));
      };

      if (abortSignal) {
        if (abortSignal.aborted) {
          onAbort();
          return;
        }
        abortSignal.addEventListener("abort", onAbort, { once: true });
      }

      let heldPct = 0;
      let lastPeakTs = 0;

      processor.onaudioprocess = (ev) => {
        if (finished) return;
        const inp = ev.inputBuffer.getChannelData(0);
        const copy = new Float32Array(inp.length);
        copy.set(inp);
        chunks.push(copy);
        collected += copy.length;

        if (typeof onLevel === "function") {
          const info = computeSignalLevel(copy, appliedGain);
          const now = Date.now();
          if (info.pct >= heldPct) {
            heldPct = info.pct;
            lastPeakTs = now;
          } else if (now - lastPeakTs > 420) {
            heldPct = Math.max(info.pct, heldPct - 4);
          }
          onLevel(Math.round(heldPct), info);
        }

        if (collected >= targetSamples) {
          finished = true;
          if (abortSignal) abortSignal.removeEventListener("abort", onAbort);
          cleanup();
          const merged = new Float32Array(collected);
          let off = 0;
          for (let i = 0; i < chunks.length; i++) {
            merged.set(chunks[i], off);
            off += chunks[i].length;
          }
          resolve({ samples: merged, sampleRate });
        }
      };

      mediaSource.connect(processor);
      processor.connect(zeroGain);
      zeroGain.connect(audioCtx.destination);
    });
  }

  return {
    fft,
    buildChirpReference,
    analyzeRecordingGap,
    solveOptimalDelay,
    pickCalibrationOffsets,
    computeSignalLevel,
    recordMicrophoneChunk,
  };
});

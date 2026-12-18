/* Midio TrueRoom – 100 % lokal Akustisk Romkorreksjon i nettleseren (4096-pt FFT + Stående-bølge løser) */
(function (root, factory) {
  if (typeof module === "object" && module.exports) {
    module.exports = factory();
  } else {
    root.MidioTrueRoom = factory();
  }
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  const ISO_BANDS_HZ = [31.25, 62.5, 125, 250, 500, 1000, 2000, 4000, 8000, 16000];
  // Harmonisk balansert stue-målkurve (lett varme i øvre bass, nøytral stemme, naturlig myk romavrulling i øvre diskant)
  const ROOM_TARGET_DB = [1.0, 1.5, 1.0, 0.3, 0.0, 0.0, -0.3, -0.8, -1.4, -2.0];
  // Kompensasjon for MEMS-mobilmikrofoners typiske lavfrekvens-avrulling under 55 Hz + sveipets pink-tilt
  const MIC_LF_COMP_DB = [2.4, 0.7, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0];

  function fftInPlace(re, im) {
    const n = re.length;
    for (let i = 1, j = 0; i < n; i++) {
      let bit = n >> 1;
      for (; j & bit; bit >>= 1) j ^= bit;
      j ^= bit;
      if (i < j) {
        const tr = re[i]; re[i] = re[j]; re[j] = tr;
        const ti = im[i]; im[i] = im[j]; im[j] = ti;
      }
    }
    for (let len = 2; len <= n; len <<= 1) {
      const half = len >> 1;
      const ang = (-2 * Math.PI) / len;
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
          const nwRe = wRe * wLenRe - wIm * wLenIm;
          wIm = wRe * wLenIm + wIm * wLenRe;
          wRe = nwRe;
        }
      }
    }
  }

  function analyzeSweepPcm(samples, sampleRate, spec) {
    const cfg = Object.assign(
      {
        lead_silence_sec: 0.55,
        sweep_sec: 10.8,
        f0_hz: 28.0,
        f1_hz: 17500.0,
        pink_tilt_base: 0.84,
        pink_tilt_exp: 4.5,
      },
      spec || {}
    );

    const nFft = 4096;
    const hop = 2048;
    if (!samples || samples.length < Math.round(sampleRate * 4.5)) {
      return { ok: false, reason: "too_short" };
    }

    const hann = new Float32Array(nFft);
    for (let i = 0; i < nFft; i++) {
      hann[i] = 0.5 * (1 - Math.cos((2 * Math.PI * i) / (nFft - 1)));
    }

    const binHz = sampleRate / nFft;
    const sqrt2 = Math.SQRT2;
    const bandRanges = ISO_BANDS_HZ.map((fc) => {
      const lo = Math.max(1, Math.floor((fc / sqrt2) / binHz));
      const hi = Math.min((nFft >> 1) - 1, Math.ceil((fc * sqrt2) / binHz));
      return [lo, Math.max(lo, hi), fc];
    });

    const noiseFramesEnd = Math.min(samples.length - nFft, Math.max(nFft, Math.floor(sampleRate * (cfg.lead_silence_sec * 0.78))));
    const noisePow = new Float64Array(10);
    let noiseWinCount = 0;

    const re = new Float64Array(nFft);
    const im = new Float64Array(nFft);

    for (let off = 0; off + nFft <= noiseFramesEnd; off += hop) {
      for (let i = 0; i < nFft; i++) {
        re[i] = samples[off + i] * hann[i];
        im[i] = 0;
      }
      fftInPlace(re, im);
      for (let b = 0; b < 10; b++) {
        const [lo, hi] = bandRanges[b];
        let p = 0;
        for (let k = lo; k <= hi; k++) p += re[k] * re[k] + im[k] * im[k];
        noisePow[b] += p / Math.max(1, hi - lo + 1);
      }
      noiseWinCount += 1;
    }
    if (noiseWinCount > 0) {
      for (let b = 0; b < 10; b++) noisePow[b] /= noiseWinCount;
    }

    const sweepStart = Math.floor(sampleRate * (cfg.lead_silence_sec * 0.9));
    const sigPow = new Float64Array(10);
    const peakWinPow = new Float64Array(10);
    let sigWinCount = 0;

    for (let off = sweepStart; off + nFft <= samples.length; off += hop) {
      for (let i = 0; i < nFft; i++) {
        re[i] = samples[off + i] * hann[i];
        im[i] = 0;
      }
      fftInPlace(re, im);
      for (let b = 0; b < 10; b++) {
        const [lo, hi] = bandRanges[b];
        let p = 0;
        for (let k = lo; k <= hi; k++) p += re[k] * re[k] + im[k] * im[k];
        const avgP = p / Math.max(1, hi - lo + 1);
        const cleanP = Math.max(0, avgP - noisePow[b] * 1.15);
        sigPow[b] += cleanP;
        if (cleanP > peakWinPow[b]) peakWinPow[b] = cleanP;
      }
      sigWinCount += 1;
    }

    if (sigWinCount < 6) {
      return { ok: false, reason: "too_short" };
    }

    // Sjekk SNR i mellomtone (250 Hz - 2 kHz) så vi avviser måling dersom høyttalerne var dempet
    let midSnrSum = 0;
    for (let b = 3; b <= 6; b++) {
      const snrLin = (peakWinPow[b] + 1e-12) / (noisePow[b] + 1e-12);
      midSnrSum += 10 * Math.log10(snrLin);
    }
    const avgMidSnrDb = midSnrSum / 4.0;
    if (avgMidSnrDb < 6.5) {
      return { ok: false, reason: "low_snr", snrDb: Math.round(avgMidSnrDb * 10) / 10 };
    }

    // Konverter til dB og kompenser for log-sveipets 1/f energitetthet + pink-tilt + MEMS LF
    const lnSpan = Math.log(cfg.f1_hz / cfg.f0_hz);
    const rawDb = new Array(10);
    for (let b = 0; b < 10; b++) {
      const fc = ISO_BANDS_HZ[b];
      const prog = Math.max(0, Math.min(1, Math.log(fc / cfg.f0_hz) / lnSpan));
      const sweepTiltAmp = Math.pow(cfg.pink_tilt_base, prog * cfg.pink_tilt_exp);
      const sweepTiltCompDb = -20 * Math.log10(sweepTiltAmp);
      // I et log-sveip med oktavbånd-integrasjon ([fc/√2..fc*√2]) bruker sveipet like lang tid per oktav!
      // Men antall FFT-bins øker proporsjonalt med fc, så gjennomsnitt per bin (avgP) skalerer som 1/fc (+3 dB/oktav kompensasjon):
      const binDensityCompDb = 10 * Math.log10(fc / 1000.0);
      const meanP = sigPow[b] / sigWinCount;
      rawDb[b] = 10 * Math.log10(meanP + 1e-12) + binDensityCompDb + sweepTiltCompDb + MIC_LF_COMP_DB[b];
    }

    // Normaliser rundt mellomtonens median (250, 500, 1k, 2k Hz)
    const midAnchor = [rawDb[3], rawDb[4], rawDb[5], rawDb[6]].sort((a, b) => a - b);
    const refDb = 0.5 * (midAnchor[1] + midAnchor[2]);
    const measuredRelDb = rawDb.map((v) => Math.round(Math.max(-18, Math.min(18, v - refDb)) * 10) / 10);

    // Beregn asymmetrisk invers korreksjon (demp rom-resonanser opptil -8,5 dB, løft akustiske dipper varsomt maks +4,5 dB)
    const unsmoothed = new Array(10);
    for (let b = 0; b < 10; b++) {
      const diff = ROOM_TARGET_DB[b] - measuredRelDb[b];
      if (diff < 0) {
        unsmoothed[b] = Math.max(-8.5, diff * 0.78);
      } else {
        // Unngå kraftig boost i dypeste sub-bass (31 Hz) og ekstreme fase-nuller
        const maxBoost = b === 0 ? 3.0 : 4.5;
        unsmoothed[b] = Math.min(maxBoost, diff * 0.55);
      }
    }

    // Psykoakustisk 3-punkts oktavglatting så lyden oppleves naturlig og fasekoherent
    const correctionDb = new Array(10);
    for (let b = 0; b < 10; b++) {
      const prev = unsmoothed[Math.max(0, b - 1)];
      const cur = unsmoothed[b];
      const next = unsmoothed[Math.min(9, b + 1)];
      const val = 0.18 * prev + 0.64 * cur + 0.18 * next;
      correctionDb[b] = Math.round(Math.max(-10, Math.min(6, val)) * 10) / 10;
    }

    return {
      ok: true,
      snrDb: Math.round(avgMidSnrDb * 10) / 10,
      measuredDb: measuredRelDb,
      targetDb: ROOM_TARGET_DB.slice(),
      correctionDb,
    };
  }

  async function recordAndAnalyzeRoom(durationSec, spec, onProgress, abortSignal) {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      throw new Error("Nettleseren støtter ikke mikrofontilgang (krever HTTPS).");
    }
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        echoCancellation: false,
        noiseSuppression: false,
        autoGainControl: false,
        channelCount: 1,
      },
      video: false,
    });

    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    const ctx = new AudioCtx();
    const sr = ctx.sampleRate;
    const totalNeeded = Math.ceil(sr * durationSec);
    const chunks = [];
    let collected = 0;

    const src = ctx.createMediaStreamSource(stream);
    const analyser = ctx.createAnalyser();
    analyser.fftSize = 1024;
    analyser.smoothingTimeConstant = 0.55;
    const proc = ctx.createScriptProcessor(4096, 1, 1);
    const muteGain = ctx.createGain();
    muteGain.gain.value = 0;

    src.connect(analyser);
    analyser.connect(proc);
    proc.connect(muteGain);
    muteGain.connect(ctx.destination);

    const freqBins = new Uint8Array(analyser.frequencyBinCount);
    const startedAt = performance.now();

    return new Promise((resolve, reject) => {
      let finished = false;
      const cleanup = () => {
        if (finished) return;
        finished = true;
        try { proc.disconnect(); src.disconnect(); analyser.disconnect(); muteGain.disconnect(); } catch (_e) {}
        stream.getTracks().forEach((t) => t.stop());
        try { ctx.close(); } catch (_e) {}
      };

      if (abortSignal) {
        abortSignal.addEventListener("abort", () => {
          cleanup();
          reject(new Error("aborted"));
        });
      }

      proc.onaudioprocess = (ev) => {
        if (finished) return;
        const ch0 = ev.inputBuffer.getChannelData(0);
        const copy = new Float32Array(ch0.length);
        copy.set(ch0);
        chunks.push(copy);
        collected += copy.length;

        if (typeof onProgress === "function") {
          let sumSq = 0;
          for (let i = 0; i < copy.length; i += 2) sumSq += copy[i] * copy[i];
          const rms = Math.sqrt(sumSq / Math.max(1, copy.length >> 1));
          const dbfs = Math.max(-72, Math.round(20 * Math.log10(rms + 1e-5)));
          analyser.getByteFrequencyData(freqBins);
          const liveBands = ISO_BANDS_HZ.map((fc) => {
            const idx = Math.min(freqBins.length - 1, Math.max(1, Math.round((fc * analyser.fftSize) / sr)));
            return Math.round((freqBins[idx] / 255) * 100);
          });
          const elapsed = (performance.now() - startedAt) / 1000;
          const pct = Math.min(100, Math.round((elapsed / durationSec) * 100));
          onProgress({ pct, dbfs, liveBands, elapsedSec: elapsed });
        }

        if (collected >= totalNeeded) {
          cleanup();
          const full = new Float32Array(collected);
          let pos = 0;
          for (const c of chunks) {
            full.set(c, pos);
            pos += c.length;
          }
          resolve(analyzeSweepPcm(full, sr, spec));
        }
      };
    });
  }

  return {
    ISO_BANDS_HZ,
    ROOM_TARGET_DB,
    analyzeSweepPcm,
    recordAndAnalyzeRoom,
  };
});

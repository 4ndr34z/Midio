/* 100 % selvforsynt, offline ISO/IEC 18004 QR-kode SVG-generator (Versjon 1–6, Byte-modus, ECC Level L)
 * - Ingen eksterne API-er, ingen CDN, kun ren DOM-bygging (createElementNS SVG).
 */
(function () {
  "use strict";

  // Kapasitet for Byte-modus ved ECC Level L: V1..V6 -> [totalCodewords, dataCodewords, ecCodewords]
  const VERSION_SPECS = [
    null,
    { ver: 1, size: 21, dataBytes: 19, ecBytes: 7, align: [] },
    { ver: 2, size: 25, dataBytes: 34, ecBytes: 10, align: [6, 18] },
    { ver: 3, size: 29, dataBytes: 55, ecBytes: 15, align: [6, 22] },
    { ver: 4, size: 33, dataBytes: 80, ecBytes: 20, align: [6, 26] },
    { ver: 5, size: 37, dataBytes: 108, ecBytes: 26, align: [6, 30] },
    { ver: 6, size: 41, dataBytes: 136, ecBytes: 18, blocks: 2, align: [6, 34] },
  ];

  const GF_EXP = new Uint8Array(512);
  const GF_LOG = new Uint8Array(256);
  (function initGalois() {
    let x = 1;
    for (let i = 0; i < 255; i += 1) {
      GF_EXP[i] = x;
      GF_LOG[x] = i;
      x <<= 1;
      if (x & 0x100) x ^= 0x11d;
    }
    for (let i = 255; i < 512; i += 1) {
      GF_EXP[i] = GF_EXP[i - 255];
    }
  })();

  function gfMul(a, b) {
    if (a === 0 || b === 0) return 0;
    return GF_EXP[GF_LOG[a] + GF_LOG[b]];
  }

  function rsGeneratorPoly(degree) {
    let poly = new Uint8Array([1]);
    for (let i = 0; i < degree; i += 1) {
      const next = new Uint8Array(poly.length + 1);
      const factor = GF_EXP[i];
      for (let j = 0; j < poly.length; j += 1) {
        next[j] ^= poly[j];
        next[j + 1] ^= gfMul(poly[j], factor);
      }
      poly = next;
    }
    return poly;
  }

  function rsComputeRemainder(data, ecLen) {
    const gen = rsGeneratorPoly(ecLen);
    const rem = new Uint8Array(ecLen);
    for (let i = 0; i < data.length; i += 1) {
      const lead = data[i] ^ rem[0];
      for (let j = 0; j < ecLen - 1; j += 1) {
        rem[j] = rem[j + 1] ^ gfMul(gen[j + 1], lead);
      }
      rem[ecLen - 1] = gfMul(gen[ecLen], lead);
    }
    return rem;
  }

  function encodeCodewords(utf8Bytes, spec) {
    const bits = [];
    const pushBits = (val, count) => {
      for (let i = count - 1; i >= 0; i -= 1) {
        bits.push((val >>> i) & 1);
      }
    };
    // Mode 0100 (Byte), 8-bit lengde for V1..V9
    pushBits(0b0100, 4);
    pushBits(utf8Bytes.length, 8);
    for (let i = 0; i < utf8Bytes.length; i += 1) {
      pushBits(utf8Bytes[i], 8);
    }
    const maxBits = spec.dataBytes * 8;
    const term = Math.min(4, maxBits - bits.length);
    for (let i = 0; i < term; i += 1) bits.push(0);
    while (bits.length % 8 !== 0) bits.push(0);

    const dataCw = new Uint8Array(spec.dataBytes);
    const byteCount = bits.length / 8;
    for (let i = 0; i < byteCount; i += 1) {
      let b = 0;
      for (let k = 0; k < 8; k += 1) b = (b << 1) | bits[i * 8 + k];
      dataCw[i] = b;
    }
    const pads = [0xec, 0x11];
    for (let i = byteCount; i < spec.dataBytes; i += 1) {
      dataCw[i] = pads[(i - byteCount) & 1];
    }

    if (spec.blocks === 2) {
      const half = spec.dataBytes / 2;
      const b1 = dataCw.subarray(0, half);
      const b2 = dataCw.subarray(half);
      const e1 = rsComputeRemainder(b1, spec.ecBytes);
      const e2 = rsComputeRemainder(b2, spec.ecBytes);
      const out = new Uint8Array(spec.dataBytes + spec.ecBytes * 2);
      let idx = 0;
      for (let i = 0; i < half; i += 1) {
        out[idx++] = b1[i];
        out[idx++] = b2[i];
      }
      for (let i = 0; i < spec.ecBytes; i += 1) {
        out[idx++] = e1[i];
        out[idx++] = e2[i];
      }
      return out;
    }

    const ecCw = rsComputeRemainder(dataCw, spec.ecBytes);
    const out = new Uint8Array(spec.dataBytes + spec.ecBytes);
    out.set(dataCw, 0);
    out.set(ecCw, spec.dataBytes);
    return out;
  }

  function computeFormatBits(eccLevelBits, maskNum) {
    const data = ((eccLevelBits & 3) << 3) | (maskNum & 7);
    let rem = data << 10;
    for (let i = 14; i >= 10; i -= 1) {
      if ((rem >>> i) & 1) {
        rem ^= 0x537 << (i - 10);
      }
    }
    return (((data << 10) | rem) ^ 0x5412) & 0x7fff;
  }

  function buildQrMatrix(text) {
    const utf8 = new TextEncoder().encode(String(text || ""));
    let spec = null;
    for (let v = 1; v < VERSION_SPECS.length; v += 1) {
      // 4 (mode) + 8 (len) = 12 bits overhead -> dataBytes - 2 er trygg maksgrense
      if (utf8.length <= VERSION_SPECS[v].dataBytes - 2) {
        spec = VERSION_SPECS[v];
        break;
      }
    }
    if (!spec) return null;

    const n = spec.size;
    const mod = Array.from({ length: n }, () => new Uint8Array(n));
    const isFunc = Array.from({ length: n }, () => new Uint8Array(n));

    const setFunc = (r, c, dark) => {
      if (r < 0 || c < 0 || r >= n || c >= n) return;
      mod[r][c] = dark ? 1 : 0;
      isFunc[r][c] = 1;
    };

    const drawFinder = (topR, leftC) => {
      for (let dr = -1; dr <= 7; dr += 1) {
        for (let dc = -1; dc <= 7; dc += 1) {
          const r = topR + dr;
          const c = leftC + dc;
          if (r < 0 || c < 0 || r >= n || c >= n) continue;
          const inOuter = dr >= 0 && dr <= 6 && dc >= 0 && dc <= 6;
          const onBorder = dr === 0 || dr === 6 || dc === 0 || dc === 6;
          const inCore = dr >= 2 && dr <= 4 && dc >= 2 && dc <= 4;
          setFunc(r, c, inOuter && (onBorder || inCore));
        }
      }
    };

    drawFinder(0, 0);
    drawFinder(0, n - 7);
    drawFinder(n - 7, 0);

    for (let i = 8; i < n - 8; i += 1) {
      setFunc(6, i, i % 2 === 0);
      setFunc(i, 6, i % 2 === 0);
    }

    const align = spec.align;
    for (let i = 0; i < align.length; i += 1) {
      for (let j = 0; j < align.length; j += 1) {
        if ((i === 0 && j === 0) || (i === 0 && j === align.length - 1) || (i === align.length - 1 && j === 0)) {
          continue;
        }
        const cr = align[i];
        const cc = align[j];
        for (let dr = -2; dr <= 2; dr += 1) {
          for (let dc = -2; dc <= 2; dc += 1) {
            const dist = Math.max(Math.abs(dr), Math.abs(dc));
            setFunc(cr + dr, cc + dc, dist !== 1);
          }
        }
      }
    }

    // Reserver format-informasjon + Dark Module
    for (let i = 0; i <= 8; i += 1) {
      if (i !== 6) {
        if (!isFunc[8][i]) setFunc(8, i, false);
        if (!isFunc[i][8]) setFunc(i, 8, false);
      }
    }
    for (let i = 0; i < 8; i += 1) {
      setFunc(8, n - 1 - i, false);
      if (i < 7) setFunc(n - 1 - i, 8, false);
    }
    setFunc(n - 8, 8, true);

    const codewords = encodeCodewords(utf8, spec);
    let bitIdx = 0;
    const totalBits = codewords.length * 8;
    let upward = true;
    for (let right = n - 1; right >= 1; right -= 2) {
      if (right === 6) right = 5;
      for (let vert = 0; vert < n; vert += 1) {
        const r = upward ? n - 1 - vert : vert;
        for (let j = 0; j < 2; j += 1) {
          const c = right - j;
          if (!isFunc[r][c]) {
            let dark = 0;
            if (bitIdx < totalBits) {
              dark = (codewords[bitIdx >>> 3] >>> (7 - (bitIdx & 7))) & 1;
              bitIdx += 1;
            }
            // Mask 0: (r + c) % 2 === 0
            if ((r + c) % 2 === 0) dark ^= 1;
            mod[r][c] = dark;
          }
        }
      }
      upward = !upward;
    }

    // Skriv BCH(15,5) formatbits for ECC Level L (0b01) og Mask 0 iht. ISO/IEC 18004 Figur 25
    const fmt = computeFormatBits(0b01, 0);
    for (let i = 0; i <= 5; i += 1) setFunc(i, 8, ((fmt >>> i) & 1) === 1);
    setFunc(7, 8, ((fmt >>> 6) & 1) === 1);
    setFunc(8, 8, ((fmt >>> 7) & 1) === 1);
    setFunc(8, 7, ((fmt >>> 8) & 1) === 1);
    for (let i = 9; i < 15; i += 1) setFunc(8, 14 - i, ((fmt >>> i) & 1) === 1);

    for (let i = 0; i < 8; i += 1) setFunc(8, n - 1 - i, ((fmt >>> i) & 1) === 1);
    for (let i = 8; i < 15; i += 1) setFunc(n - 15 + i, 8, ((fmt >>> i) & 1) === 1);
    setFunc(n - 8, 8, true);

    return mod;
  }

  function buildQrSvgElement(text, pxSize) {
    const matrix = buildQrMatrix(text);
    if (!matrix) return null;
    const n = matrix.length;
    const quiet = 3;
    const total = n + quiet * 2;
    const NS = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(NS, "svg");
    const dim = Math.max(96, Number(pxSize) || 148);
    svg.setAttribute("viewBox", "0 0 " + total + " " + total);
    svg.setAttribute("width", String(dim));
    svg.setAttribute("height", String(dim));
    svg.setAttribute("shape-rendering", "crispEdges");
    svg.style.display = "block";
    svg.style.borderRadius = "12px";

    const bg = document.createElementNS(NS, "rect");
    bg.setAttribute("width", String(total));
    bg.setAttribute("height", String(total));
    bg.setAttribute("fill", "#ffffff");
    svg.appendChild(bg);

    const parts = [];
    for (let r = 0; r < n; r += 1) {
      for (let c = 0; c < n; c += 1) {
        if (matrix[r][c]) {
          parts.push("M" + (c + quiet) + " " + (r + quiet) + "h1v1h-1z");
        }
      }
    }
    const path = document.createElementNS(NS, "path");
    path.setAttribute("d", parts.join(""));
    path.setAttribute("fill", "#09090b");
    svg.appendChild(path);
    return svg;
  }

  window.__midioBuildQrMatrix = buildQrMatrix;
  window.__midioBuildQrSvgElement = buildQrSvgElement;
})();

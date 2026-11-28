/**
 * Chain hole detection, shared by the charm-bar builder (automatic slot
 * placement at runtime) and the ?trace=1 tracer tool (merchant preview).
 *
 * How it works: chain photos are studio shots on a near-white backdrop, so
 * every non-white pixel is chain. From the mask's centroid we sweep 240
 * angular bins and take the MEDIAN radius of chain pixels per bin, that
 * lands mid-thickness of the chain at each angle (i.e. where the links'
 * holes are) and shrugs off drop shadows and reflections. Works for any
 * closed star-convex loop (oval / teardrop chains). Bins within ±25° of
 * straight-up are skipped (that's the clasp, no charms there), then n
 * points are placed at equal arc-length along the remaining loop, clockwise
 * from just right of the clasp.
 *
 * window.CharmHoleDetect.detect(url, n)  → Promise<{holes, natW, natH}>
 *   holes: [[x%, y%], ...] in IMAGE-relative percentages.
 * window.CharmHoleDetect.toBoxPct(det, boxW, boxH) → [[x%, y%], ...]
 *   converts image-% → box-% for an image object-fit: contained + centred
 *   in a box (only the ASPECT of the box matters, so results are
 *   viewport-independent, same coords on mobile and desktop).
 */

(function () {
  function loadImage(url) {
    return new Promise((resolve, reject) => {
      const img = new Image();
      img.crossOrigin = 'anonymous';   // Shopify CDN sends ACAO:*, canvas stays readable
      img.onload = () => resolve(img);
      img.onerror = () => reject(new Error('image failed to load'));
      img.src = url;
    });
  }

  async function detect(url, n) {
    const img = await loadImage(url);
    const W = 360;
    const H = Math.max(1, Math.round(img.naturalHeight / img.naturalWidth * W));
    const c = document.createElement('canvas');
    c.width = W; c.height = H;
    const ctx = c.getContext('2d', { willReadFrequently: true });
    ctx.drawImage(img, 0, 0, W, H);
    const { data } = ctx.getImageData(0, 0, W, H);

    // 1. Mask + centroid. min-channel > 228 = backdrop/soft shadow, skip.
    const mask = [];
    let sx = 0, sy = 0, count = 0;
    for (let y = 0; y < H; y++) {
      for (let x = 0; x < W; x++) {
        const i = (y * W + x) * 4;
        if (data[i + 3] < 40) continue;                                // transparent
        if (Math.min(data[i], data[i + 1], data[i + 2]) > 228) continue; // near-white
        mask.push(x, y);
        sx += x; sy += y; count++;
      }
    }
    if (count < 200) throw new Error('could not find the chain (photo too light?)');
    const cx = sx / count, cy = sy / count;

    // 2. Radii per angular bin (kept as lists so we can take the median, 
    //    robust against the product-shot drop shadow under the chain).
    const BINS = 240;
    const bins = Array.from({ length: BINS }, () => []);
    for (let k = 0; k < mask.length; k += 2) {
      const dx = mask[k] - cx, dy = mask[k + 1] - cy;
      const b = Math.floor((Math.atan2(dy, dx) + Math.PI) / (2 * Math.PI) * BINS) % BINS;
      bins[b].push(Math.hypot(dx, dy));
    }

    // 3. Loop points, keyed by clockwise-angle-from-top, clasp zone skipped.
    const CLASP_GAP = 25 * Math.PI / 180;
    const loop = [];
    for (let b = 0; b < BINS; b++) {
      if (bins[b].length < 5) continue;                 // speckle noise
      const ang = ((b + 0.5) / BINS) * 2 * Math.PI - Math.PI;
      const key = (ang + Math.PI / 2 + 2 * Math.PI) % (2 * Math.PI);  // 0 = straight up, clockwise
      if (Math.min(key, 2 * Math.PI - key) < CLASP_GAP) continue;     // clasp zone
      bins[b].sort((a, z) => a - z);
      const r = bins[b][Math.floor(bins[b].length / 2)];              // median radius
      loop.push({ key, x: cx + Math.cos(ang) * r, y: cy + Math.sin(ang) * r });
    }
    if (loop.length < 8) throw new Error('chain outline too sparse');
    loop.sort((a, b) => a.key - b.key);

    // 4. Equal arc-length resample, inset 3% from each end (off the clasp).
    const d = [0];
    for (let i = 1; i < loop.length; i++) {
      d.push(d[i - 1] + Math.hypot(loop[i].x - loop[i - 1].x, loop[i].y - loop[i - 1].y));
    }
    const total = d[d.length - 1];
    if (!total) throw new Error('degenerate chain outline');
    const holes = [];
    for (let i = 0; i < n; i++) {
      const t = (0.03 + 0.94 * (n === 1 ? 0.5 : i / (n - 1))) * total;
      let j = 1;
      while (j < d.length - 1 && d[j] < t) j++;
      const f = (t - d[j - 1]) / Math.max(1e-6, d[j] - d[j - 1]);
      holes.push([
        (loop[j - 1].x + (loop[j].x - loop[j - 1].x) * f) / W * 100,
        (loop[j - 1].y + (loop[j].y - loop[j - 1].y) * f) / H * 100,
      ]);
    }
    return { holes, natW: img.naturalWidth, natH: img.naturalHeight };
  }

  // Where an image lands inside a box under object-fit: contain, centred.
  function containRect(natW, natH, boxW, boxH) {
    const s = Math.min(boxW / natW, boxH / natH);
    const w = natW * s, h = natH * s;
    return { left: (boxW - w) / 2, top: (boxH - h) / 2, width: w, height: h };
  }

  function toBoxPct(det, boxW, boxH) {
    const fit = containRect(det.natW, det.natH, boxW, boxH);
    return det.holes.map(([px, py]) => [
      +(((fit.left + px / 100 * fit.width) / boxW) * 100).toFixed(2),
      +(((fit.top + py / 100 * fit.height) / boxH) * 100).toFixed(2),
    ]);
  }

  window.CharmHoleDetect = { detect, toBoxPct };
})();

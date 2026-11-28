/**
 * Chain tracer, an overlay tool that lets a merchant record the chain's
 * actual attach points on the charm-bar page. Outputs the JSON that goes
 * into a bracelet product's chain.hole_positions metafield.
 *
 * Activated ONLY when the URL has `?trace=1` (so shoppers never see it).
 *
 * Two ways to trace:
 *   ✨ AUTO, click "Auto-trace": the tool loads the selected chain's
 *      photo, masks the non-white pixels (the chain), walks the loop and
 *      drops N evenly-spaced hole points automatically. Drag any dot to
 *      fine-tune; click to add extras; Undo removes the last.
 *   MANUAL, click each hole yourself, same as before.
 *
 * Batch mode: "ALL" runs auto-detection over EVERY base in the picker
 * (both bracelet + necklace groups) and emits one JSON blob. Save it as
 * hole-positions.json and run:
 *   node scripts/shopify-admin/apply-hole-positions.mjs hole-positions.json
 * to write every product's chain.hole_positions metafield in one go, 
 * no per-chain clicking or copy-pasting.
 */

(function () {
  const params = new URLSearchParams(location.search);
  if (params.get('trace') !== '1') return;

  document.addEventListener('DOMContentLoaded', init);
  function init() {
    const builder = document.querySelector('charm-bar-builder');
    if (!builder) return;
    const canvas = builder.querySelector('[data-canvas]');
    if (!canvas) return;

    // Build the tracer overlay
    const overlay = document.createElement('div');
    overlay.className = 'cb-tracer';
    overlay.innerHTML = `
      <div class="cb-tracer__toolbar">
        <strong>Chain tracer</strong>
        <span class="cb-tracer__count" data-count>0 points</span>
        <label class="cb-tracer__ctl">holes <input type="number" data-hole-count min="3" max="40" step="1" value="12"></label>
        <button type="button" data-auto>&#10024; Auto-trace</button>
        <button type="button" data-auto-all title="Auto-detect every base in the picker and export one JSON for apply-hole-positions.mjs">ALL</button>
        <button type="button" data-undo>Undo last</button>
        <button type="button" data-clear>Clear</button>
        <button type="button" data-close>Close</button>
      </div>
      <svg class="cb-tracer__svg" data-svg viewBox="0 0 100 100" preserveAspectRatio="none"></svg>
      <div class="cb-tracer__panel" data-panel>
        <p class="cb-tracer__help">
          <strong>&#10024; Auto-trace</strong> detects the holes for you, then
          <strong>drag any dot</strong> to fine-tune, click to add more, or trace
          manually by clicking each <strong>hole in the chain</strong>.
        </p>
        <pre class="cb-tracer__output" data-output>(no points yet)</pre>
        <button type="button" data-copy>Copy hole positions</button>
        <p class="cb-tracer__save-help" data-save-help>
          Paste this JSON into the selected product's metafield
          <code>chain.hole_positions</code> (Admin → Products → your chain → Metafields).
          Save. Reload without ?trace=1 → slots snap to these points.
        </p>
      </div>
    `;
    canvas.appendChild(overlay);

    // HTML dot layer, SVG viewBox stretched non-uniformly on the new
    // portrait canvas caused visual dots to appear offset from clicks.
    // Plain HTML absolute-positioned in % space stays 1:1 with clicks.
    const dots = document.createElement('div');
    dots.className = 'cb-tracer__dots';
    overlay.appendChild(dots);

    const points = [];
    const svg = overlay.querySelector('[data-svg]');
    const countEl = overlay.querySelector('[data-count]');
    const outputEl = overlay.querySelector('[data-output]');
    const saveHelpEl = overlay.querySelector('[data-save-help]');
    const holeCountInput = overlay.querySelector('[data-hole-count]');
    const autoBtn = overlay.querySelector('[data-auto]');
    const autoAllBtn = overlay.querySelector('[data-auto-all]');

    // Default hole count = the builder's current slot count when known.
    if (builder.slotCount) holeCountInput.value = String(builder.slotCount);

    canvas.addEventListener('click', (e) => {
      // Only handle clicks on the canvas itself, not on the toolbar/panel/dots
      if (overlay.querySelector('.cb-tracer__toolbar').contains(e.target)) return;
      if (overlay.querySelector('.cb-tracer__panel').contains(e.target)) return;
      if (e.target.closest && e.target.closest('.cb-tracer__dot')) return;
      if (suppressClick) return;   // tail end of a dot drag
      const rect = canvas.getBoundingClientRect();
      const xPct = ((e.clientX - rect.left) / rect.width) * 100;
      const yPct = ((e.clientY - rect.top) / rect.height) * 100;
      points.push({ x: xPct, y: yPct });
      redraw();
    });

    // Drag a dot to fine-tune its position (essential after auto-trace).
    // Listeners go on window so redraw() rebuilding the dot mid-drag is fine.
    let suppressClick = false;
    dots.addEventListener('pointerdown', (e) => {
      const dot = e.target.closest('.cb-tracer__dot');
      if (!dot || dot.classList.contains('cb-tracer__dot--existing')) return;
      const idx = parseInt(dot.dataset.idx, 10);
      if (Number.isNaN(idx)) return;
      e.preventDefault();
      let moved = false;
      const onMove = (ev) => {
        const rect = canvas.getBoundingClientRect();
        points[idx].x = Math.min(100, Math.max(0, ((ev.clientX - rect.left) / rect.width) * 100));
        points[idx].y = Math.min(100, Math.max(0, ((ev.clientY - rect.top) / rect.height) * 100));
        moved = true;
        redraw();
      };
      const onUp = () => {
        window.removeEventListener('pointermove', onMove);
        window.removeEventListener('pointerup', onUp);
        if (moved) {
          // The click that follows pointerup would add a stray point, eat it.
          suppressClick = true;
          setTimeout(() => { suppressClick = false; }, 0);
        }
      };
      window.addEventListener('pointermove', onMove);
      window.addEventListener('pointerup', onUp);
    });

    overlay.querySelector('[data-undo]').addEventListener('click', () => { points.pop(); redraw(); });
    overlay.querySelector('[data-clear]').addEventListener('click', () => { points.length = 0; redraw(); });
    overlay.querySelector('[data-close]').addEventListener('click', () => {
      const url = new URL(location.href);
      url.searchParams.delete('trace');
      location.replace(url.toString());
    });
    overlay.querySelector('[data-copy]').addEventListener('click', () => {
      navigator.clipboard.writeText(outputEl.textContent).then(() => {
        outputEl.dataset.copied = '1';
        setTimeout(() => outputEl.removeAttribute('data-copied'), 1500);
      });
    });

    autoBtn.addEventListener('click', autoTraceSelected);
    autoAllBtn.addEventListener('click', autoTraceAll);

    function redraw() {
      countEl.textContent = points.length + ' point' + (points.length === 1 ? '' : 's');
      // HTML dots, pixel-perfect placement via % + translate(-50%,-50%).
      dots.innerHTML = '';
      for (let i = 0; i < points.length; i++) {
        const p = points[i];
        const el = document.createElement('div');
        el.className = 'cb-tracer__dot';
        el.dataset.idx = String(i);
        el.style.left = p.x + '%';
        el.style.top  = p.y + '%';
        el.textContent = String(i + 1);
        dots.appendChild(el);
      }
      // Polyline connecting the clicks, still uses SVG since it draws
      // between arbitrary points. Cleared+redrawn each click.
      svg.innerHTML = '';
      if (points.length > 1) {
        const ns = 'http://www.w3.org/2000/svg';
        const poly = document.createElementNS(ns, 'polyline');
        poly.setAttribute('points', points.map(p => `${p.x},${p.y}`).join(' '));
        poly.setAttribute('fill', 'none');
        poly.setAttribute('stroke', 'magenta');
        poly.setAttribute('stroke-width', '0.5');
        poly.setAttribute('vector-effect', 'non-scaling-stroke');
        svg.appendChild(poly);
      }
      updateOutput();
      refreshExistingHoles();
    }

    function updateOutput() {
      if (points.length < 1) {
        outputEl.textContent = '(auto-trace, or click on each hole in the chain)';
        return;
      }
      // Raw points mode: emit the exact positions as JSON. The bracelet
      // product's chain.hole_positions metafield stores this JSON verbatim;
      // the charm-bar builder places a slot at each hole.
      const rounded = points.map(p => [ +p.x.toFixed(2), +p.y.toFixed(2) ]);
      outputEl.textContent = JSON.stringify(rounded);
      outputEl.dataset.rawJson = outputEl.textContent;
    }

    /* ------------------------------------------------------------------ *
     *  AUTO-TRACE, detection lives in charm-hole-detect.js (shared with
     *  the builder's automatic runtime placement). This just converts
     *  IMAGE-% → CANVAS-% (the coords chain.hole_positions stores).
     * ------------------------------------------------------------------ */

    async function autoTrace(url, n) {
      if (!window.CharmHoleDetect) throw new Error('charm-hole-detect.js not loaded');
      const det = await window.CharmHoleDetect.detect(url, n);
      const box = canvas.getBoundingClientRect();
      return window.CharmHoleDetect.toBoxPct(det, box.width, box.height);
    }

    function holeCount() {
      const n = parseInt(holeCountInput.value, 10);
      return Number.isFinite(n) ? Math.min(40, Math.max(3, n)) : 12;
    }

    function setBusy(busy, label) {
      autoBtn.disabled = autoAllBtn.disabled = busy;
      autoBtn.textContent = busy ? (label || 'Detecting…') : '✨ Auto-trace';
    }

    async function autoTraceSelected() {
      const input = builder.querySelector('[data-base-input]:checked');
      if (!input || !input.dataset.image) {
        outputEl.textContent = '(pick a base with a photo first)';
        return;
      }
      setBusy(true);
      try {
        const holes = await autoTrace(input.dataset.image, holeCount());
        points.length = 0;
        holes.forEach(([x, y]) => points.push({ x, y }));
        redraw();
      } catch (e) {
        console.error('[cb-tracer] auto-trace failed:', e);
        outputEl.textContent = 'Auto-trace failed, ' + (e.message || e) + '. Trace manually instead.';
      }
      setBusy(false);
    }

    async function autoTraceAll() {
      const inputs = Array.from(builder.querySelectorAll('[data-base-input]'))
        .filter(inp => inp.dataset.image);
      if (!inputs.length) return;
      if (!confirm(`Auto-detect hole positions for all ${inputs.length} bases? Takes ~1s each.`)) return;
      setBusy(true);
      const out = [];
      let done = 0;
      for (const inp of inputs) {
        setBusy(true, `${++done}/${inputs.length}…`);
        try {
          const holes = await autoTrace(inp.dataset.image, holeCount());
          out.push({ variantId: inp.value, title: inp.dataset.title, holes });
        } catch (e) {
          out.push({ variantId: inp.value, title: inp.dataset.title, error: String(e.message || e) });
        }
      }
      setBusy(false);
      const failures = out.filter(o => o.error).length;
      outputEl.textContent = JSON.stringify(out, null, 1);
      saveHelpEl.innerHTML =
        `Traced ${out.length - failures}/${out.length} bases` +
        (failures ? ` (${failures} failed, trace those manually)` : '') +
        `. Copy → save as <code>hole-positions.json</code> → run<br>` +
        `<code>node scripts/shopify-admin/apply-hole-positions.mjs hole-positions.json</code><br>` +
        `to write every product's <code>chain.hole_positions</code> metafield at once.`;
      // Also preview the currently-selected base's result on the canvas.
      const sel = builder.querySelector('[data-base-input]:checked');
      const mine = sel && out.find(o => o.variantId === sel.value && o.holes);
      if (mine) {
        points.length = 0;
        mine.holes.forEach(([x, y]) => points.push({ x, y }));
        redraw();
        // redraw() overwrote the output with just this base's points, 
        // restore the full batch JSON, which is what Copy should grab.
        outputEl.textContent = JSON.stringify(out, null, 1);
      }
    }

    // Inject minimal styles inline so no separate CSS file needed
    const style = document.createElement('style');
    style.textContent = `
      .cb-tracer { position: absolute; inset: 0; z-index: 100; pointer-events: none; }
      .cb-tracer__toolbar {
        position: absolute; left: 0; right: 0; top: 0;
        background: rgba(0,0,0,0.75); color: white; padding: 8px 12px;
        display: flex; gap: 10px; align-items: center; font-size: 13px; flex-wrap: wrap;
        font-family: system-ui, sans-serif; pointer-events: auto; z-index: 2;
      }
      .cb-tracer__toolbar button { background: white; color: black; border: 0; padding: 4px 10px; border-radius: 4px; cursor: pointer; font-size: 12px; }
      .cb-tracer__toolbar button[disabled] { opacity: 0.5; cursor: wait; }
      .cb-tracer__toolbar [data-auto] { background: #ffe37a; font-weight: 700; }
      .cb-tracer__ctl { display: inline-flex; align-items: center; gap: 4px; font-size: 12px; opacity: 0.9; }
      .cb-tracer__ctl input { width: 44px; border: 0; border-radius: 4px; padding: 3px 4px; font-size: 12px; }
      .cb-tracer__count { opacity: 0.8; margin-left: auto; }
      .cb-tracer__svg { position: absolute; inset: 0; pointer-events: none; z-index: 1; }
      .cb-tracer__panel {
        position: absolute; right: -320px; top: 44px; width: 300px;
        background: rgba(0,0,0,0.85); color: white; padding: 12px;
        border-radius: 6px; font-size: 12px; font-family: system-ui, sans-serif;
        pointer-events: auto; z-index: 2; max-height: calc(100% - 60px); overflow: auto;
      }
      .cb-tracer__help { margin: 0 0 8px; opacity: 0.85; line-height: 1.4; }
      .cb-tracer__save-help { margin: 8px 0 0; opacity: 0.75; line-height: 1.4; font-size: 11px; }
      .cb-tracer__save-help code { background: rgba(255,255,255,0.15); padding: 1px 4px; border-radius: 3px; }
      /* HTML click-dots, pixel-perfect % positioning, no SVG stretch. */
      .cb-tracer__dots { position: absolute; inset: 0; pointer-events: none; z-index: 3; }
      .cb-tracer__dot {
        position: absolute;
        width: 22px; height: 22px;
        margin: -11px 0 0 -11px;         /* centre on click coord */
        background: magenta;
        color: white;
        font-size: 10px;
        font-weight: 700;
        line-height: 22px;
        text-align: center;
        border-radius: 50%;
        box-shadow: 0 0 0 2px white, 0 2px 4px rgba(0,0,0,0.35);
        pointer-events: auto;            /* draggable for fine-tuning */
        cursor: grab;
        touch-action: none;
      }
      .cb-tracer__dot:active { cursor: grabbing; }
      .cb-tracer__dot--existing {
        background: transparent;
        color: cyan;
        border: 2px dashed cyan;
        box-shadow: none;
        line-height: 18px;
        pointer-events: none;
        cursor: default;
      }
      .cb-tracer__output { background: rgba(255,255,255,0.1); padding: 8px; border-radius: 4px; white-space: pre-wrap; font-family: ui-monospace, Menlo, monospace; font-size: 11px; line-height: 1.4; margin: 0 0 8px; max-height: 200px; overflow: auto; }
      .cb-tracer__output[data-copied] { background: rgba(120,220,120,0.3); }
      .cb-tracer__panel button { background: white; color: black; border: 0; padding: 6px 12px; border-radius: 4px; cursor: pointer; font-size: 12px; }
      /* Canvas needs to be clickable via the tracer, SVG doesn't intercept clicks */
      .charm-bar__canvas:has(.cb-tracer) .charm-bar__slots { pointer-events: none; }
    `;
    document.head.appendChild(style);

    // Freeze the chain, sway animation was making dots miss the target
    // because the chain moved between clicks. Pause the sway + the
    // drop-in that fires when a new bracelet base is selected.
    const freezeStyle = document.createElement('style');
    freezeStyle.textContent = `
      .charm-bar__canvas:has(.cb-tracer) .charm-bar__bracelet-bg,
      .charm-bar__canvas:has(.cb-tracer) .charm-bar__bracelet-bg.is-just-loaded {
        animation: none !important;
        transform: none !important;
      }
    `;
    document.head.appendChild(freezeStyle);

    // DEBUG OVERLAY: show any hole positions ALREADY saved on the selected
    // bracelet, so Meg can see them line up (or not) against the chain.
    // Cyan dashed HTML circles (matches the click-dot geometry so both
    // overlays align against the same chain photo).
    function refreshExistingHoles() {
      dots.querySelectorAll('.cb-tracer__dot--existing').forEach(n => n.remove());
      const selectedInput = builder.querySelector('[data-base-input]:checked');
      if (!selectedInput) return;
      const raw = selectedInput.dataset.chainHoles;
      if (!raw) return;
      let holes;
      try { holes = JSON.parse(raw); } catch { return; }
      if (!Array.isArray(holes)) return;
      holes.forEach(([x, y], i) => {
        const el = document.createElement('div');
        el.className = 'cb-tracer__dot cb-tracer__dot--existing';
        el.style.left = x + '%';
        el.style.top  = y + '%';
        el.textContent = String(i + 1);
        dots.appendChild(el);
      });
    }
    refreshExistingHoles();
    builder.querySelectorAll('[data-base-input]').forEach(input => {
      input.addEventListener('change', () => setTimeout(refreshExistingHoles, 50));
    });

    // Reveal instruction if no bracelet is selected yet
    updateOutput();
  }
})();

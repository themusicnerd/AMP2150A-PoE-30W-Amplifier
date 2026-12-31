"use strict";

const dspGraph = (() => {
  const interaction = new WeakMap();
  const palette = {};
  // Canvas colours follow the CSS theme. Call theme() after switching it.
  function theme() {
    const css = getComputedStyle(document.documentElement);
    for (const name of ["grid", "zero", "axis", "plot", "ink", "trace", "phase", "previous", "target", "guide", "low", "mid", "high", "limiter"]) {
      palette[name] = css.getPropertyValue("--g-" + name).trim();
    }
  }
  theme();
  const clamp = (value, min, max) => Math.min(max, Math.max(min, value));
  const scale = (a, b, start, end) => ({
    map: value => start + (end - start) * (value - a) / (b - a),
    read: pixel => a + (b - a) * (pixel - start) / (end - start),
  });

  function frame(canvas, rightMargin = 18) {
    const {width, height} = canvas.getBoundingClientRect();
    if (width < 130 || height < 85) return null;
    const dpi = window.devicePixelRatio || 1;
    const w = Math.round(width * dpi), h = Math.round(height * dpi);
    if (canvas.width !== w || canvas.height !== h) {
      canvas.width = w;
      canvas.height = h;
    }
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpi, 0, 0, dpi, 0, 0);
    ctx.clearRect(0, 0, width, height);
    ctx.font = "11px 'Segoe UI Variable Text', 'Segoe UI', system-ui, sans-serif";
    const left = 53, right = width - rightMargin, top = 22, bottom = height - 38;
    const line = (x1, y1, x2, y2, color = palette.grid) => {
      ctx.strokeStyle = color;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(x1, y1);
      ctx.lineTo(x2, y2);
      ctx.stroke();
    };
    const text = (value, x, y, align = "left", color = palette.axis) => {
      ctx.fillStyle = color;
      ctx.textAlign = align;
      ctx.fillText(value, x, y);
    };
    const plot = (points, color, dashed = false, lineWidth = 1.8) => {
      ctx.save();
      ctx.beginPath();
      ctx.rect(left, top, right - left, bottom - top);
      ctx.clip();
      ctx.beginPath();
      ctx.strokeStyle = color;
      ctx.lineWidth = lineWidth;
      ctx.setLineDash(dashed ? [5, 4] : []);
      let connected = false;
      for (const point of points) {
        if (!point) { connected = false; continue; }
        if (connected) ctx.lineTo(...point);
        else ctx.moveTo(...point);
        connected = true;
      }
      ctx.stroke();
      ctx.restore();
    };
    const fill = (points, base, color) => {
      const solid = points.filter(Boolean);
      if (!solid.length) return;
      ctx.save();
      ctx.beginPath();
      ctx.rect(left, top, right - left, bottom - top);
      ctx.clip();
      ctx.beginPath();
      ctx.moveTo(solid[0][0], base);
      for (const point of solid) ctx.lineTo(...point);
      ctx.lineTo(solid.at(-1)[0], base);
      ctx.globalAlpha = 0.14;
      ctx.fillStyle = color;
      ctx.fill();
      ctx.restore();
    };
    return {fill, canvas, ctx, width, height, left, right, top, bottom, line, text, plot};
  }

  function handles(view, items) {
    const state = interaction.get(view.canvas);
    if (state) state.items = items;
    for (const item of items) {
      const {ctx} = view;
      ctx.beginPath();
      ctx.arc(item.x, item.y, item.label ? 9 : 4, 0, 2 * Math.PI);
      ctx.fillStyle = item.hollow ? palette.plot : item.color;
      ctx.fill();
      ctx.strokeStyle = item.color;
      ctx.lineWidth = item.hollow ? 1.5 : 1;
      ctx.stroke();
      if (item.label) view.text(item.label, item.x, item.y + 3.5, "center",
        item.hollow ? item.color : palette.ink);
    }
  }

  function bind(canvas) {
    const state = {items: [], drag: null};
    interaction.set(canvas, state);
    const position = event => {
      const rect = canvas.getBoundingClientRect();
      return {x: event.clientX - rect.left, y: event.clientY - rect.top};
    };
    const find = p => {
      let hit = null, best = 15;
      for (const item of state.items) {
        const d = item.distance ? item.distance(p) : Math.hypot(item.x - p.x, item.y - p.y);
        if (d < best) { best = d; hit = item; }
      }
      return hit;
    };
    canvas.addEventListener("pointerdown", event => {
      if (event.button !== 0) return;
      const origin = position(event), item = find(origin);
      if (!item) return;
      state.drag = {item, origin, pointer: event.pointerId, moved: false, shiftKey: event.shiftKey};
      canvas.setPointerCapture(event.pointerId);
      canvas.classList.add("is-dragging");
      event.preventDefault();
    });
    canvas.addEventListener("pointermove", event => {
      const p = position(event);
      if (!state.drag) { canvas.style.cursor = find(p) ? "grab" : ""; return; }
      const drag = state.drag;
      if (drag.pointer !== event.pointerId) return;
      if (drag.moved || Math.hypot(p.x - drag.origin.x, p.y - drag.origin.y) > 2) {
        drag.moved = true;
        drag.item.move(p, drag);
      }
    });
    canvas.addEventListener("wheel", event => {
      const item = find(position(event));
      if (!item?.wheel) return;
      event.preventDefault();
      item.wheel(event.deltaY < 0 ? 1 : -1);
    }, {passive: false});
    canvas.addEventListener("lostpointercapture", () => {
      state.drag = null;
      canvas.classList.remove("is-dragging");
    });
    canvas.addEventListener("pointerup", event => {
      if (canvas.hasPointerCapture(event.pointerId)) canvas.releasePointerCapture(event.pointerId);
    });
    canvas.addEventListener("pointercancel", event => {
      if (canvas.hasPointerCapture(event.pointerId)) canvas.releasePointerCapture(event.pointerId);
    });
  }

  function resetDrag(canvas) { const state = interaction.get(canvas); if (state) state.items = []; }

  function ordinate(view, values, phase, side, extra = []) {
    const valid = values.concat(extra).filter(Number.isFinite);
    const lo = phase ? Math.min(-45, ...valid) : Math.max(-60, Math.min(-18, ...valid));
    const hi = phase ? Math.max(45, ...valid) : Math.max(18, ...valid);
    const steps = phase ? [15, 30, 45, 90, 180, 360, 720, 1440, 2880, 5760] : [3, 6, 12, 24, 48, 96];
    const step = steps.find(s => (hi - lo) / s <= 6) || Math.ceil((hi - lo) / 6);
    const a = Math.floor(lo / step) * step, b = Math.ceil(hi / step) * step;
    const axis = scale(a, b, view.bottom, view.top);
    const right = side === "right", color = phase ? palette.phase : palette.axis;
    view.text(phase ? "Phase (°)" : "dB", right ? view.right : view.left, 12,
      right ? "right" : "left", color);
    for (let tick = a; tick <= b; tick += step) {
      const y = axis.map(tick);
      if (!right) view.line(view.left, y, view.right, y, tick === 0 ? palette.zero : palette.grid);
      view.text(tick, right ? view.right + 7 : view.left - 7, y + 4, right ? "left" : "right", color);
    }
    return axis;
  }

  function response(canvas, mode, curves, controls) {
    canvas.dataset.mode = mode;
    const both = mode === "both";
    const view = frame(canvas, both ? 61 : 20);
    if (!view) return;
    const {left, right, top, bottom} = view;
    const x = scale(Math.log10(20), Math.log10(20000), left, right);
    const xOf = hz => x.map(Math.log10(hz));
    const frequency = pixel => 10 ** x.read(clamp(pixel, left, right));
    const magnitude = mode !== "phase"
      ? ordinate(view, curves.flatMap(c => c.magnitude_db || []), false, "left", controls?.levels) : null;
    const phase = mode !== "magnitude"
      ? ordinate(view, curves.flatMap(c => c.phase_deg || []), true, both ? "right" : "left") : null;
    [20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000].forEach((hz, i) => {
      view.line(xOf(hz), top, xOf(hz), bottom);
      if (view.width >= 430 || i % 2 === 0 || i === 9) {
        view.text(hz >= 1000 ? hz / 1000 + "k" : String(hz), xOf(hz), bottom + 16, "center");
      }
    });
    view.text("Frequency (Hz)", right, view.height - 7, "right");

    for (const curve of curves) {
      for (const [axis, key, color] of [[magnitude, "magnitude_db", curve.color || palette.trace],
                                        [phase, "phase_deg", curve.phaseColor || palette.phase]]) {
        if (!axis || !curve[key]) continue;
        const points = curve.frequencies.map((hz, i) =>
          Number.isFinite(curve[key][i]) && hz >= 20 && hz <= 20000
            ? [xOf(hz), axis.map(curve[key][i])] : null);
        if (curve.fill && key === "magnitude_db") view.fill(points, axis.map(0), color);
        view.plot(points, color, curve.dashed, curve.width || 2);
      }
    }
    handles(view, magnitude && controls ? controls.items(view, xOf, frequency, magnitude) : []);
  }

  function transferAxes(view, floor, ceiling) {
    const x = scale(floor, 0, view.left, view.right);
    const y = scale(floor, ceiling, view.bottom, view.top);
    for (const db of [-96, -84, -72, -60, -48, -36, -24, -12, 0]) {
      if (db < floor) continue;
      view.line(x.map(db), view.top, x.map(db), view.bottom);
      view.text(db, x.map(db), view.bottom + 16, "center");
    }
    for (let db = floor; db <= ceiling; db += 12) {
      view.line(view.left, y.map(db), view.right, y.map(db));
      view.text(db, view.left - 7, y.map(db) + 4, "right");
    }
    view.text("Output (dBFS)", view.left, 12);
    view.text("Input (dBFS)", view.right, view.height - 7, "right");
    view.plot([[x.map(floor), y.map(floor)], [x.map(0), y.map(0)]], palette.zero, true, 1);
    return {x, y};
  }

  // Steady state. The chip takes compShare of the overshoot off above the
  // compressor threshold and drops expShare further below the expander one.
  function dynamicsOutput(input, stage) {
    if (!stage.enabled) return input;
    return input + stage.makeup +
      Math.min(0, input - stage.exp) * stage.expShare -
      Math.max(0, input - stage.comp) * stage.compShare;
  }

  function clipOutput(input, ceiling) {
    return Math.min(input, ceiling);
  }

  return {bind, resetDrag, palette, theme, clamp, clipOutput, dynamicsOutput, frame, handles, response, scale, transferAxes};
})();

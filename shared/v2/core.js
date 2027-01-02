/* ==========================================================================
   Operating Systems, Cycle by Cycle — Core Interactive Engine (core.js)
   ========================================================================== */

(function () {
  'use strict';

  const OS = (window.OS = {
    registry: {},
    redraws: new Set(),
    instances: new Map()
  });

  const root = document.documentElement;
  OS.reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  /* ---------- Theme Tokens ---------- */
  const TOKENS = [
    'bg', 'surface', 'sunk', 'ink', 'muted', 'faint', 'line',
    'accent', 'user', 'kernel', 'amber', 'teal', 'rose', 'violet', 'green',
    'p0', 'p1', 'p2', 'p3', 'p4', 'p5', 'p6', 'p7'
  ];

  OS.C = {};

  function readColors() {
    const cs = getComputedStyle(root);
    for (const t of TOKENS) {
      OS.C[t] = cs.getPropertyValue('--' + t).trim() || '#888888';
    }
    OS.C.palette = [0, 1, 2, 3, 4, 5, 6, 7].map((i) => OS.C['p' + i]);
  }

  readColors();

  let redrawEpoch = 0;
  const canvasItemsByRedraw = new Map();
  const stageEntries = new Map();
  const visibilityEntries = new Map();
  let sharedResizeObserver = null;
  let sharedVisibilityObserver = null;
  let mountingDepth = 0;

  function isItemVisible(item) {
    if (item.visibilityKnown) return item.visible;
    if (typeof window.IntersectionObserver !== 'function') return true;
    const r = item.stage.getBoundingClientRect();
    const vh = window.innerHeight || document.documentElement.clientHeight || 0;
    return r.bottom > 0 && r.top < vh;
  }

  function redrawAllVisibleOrMarkDirty() {
    redrawEpoch += 1;
    OS.redraws.forEach((f) => {
      try {
        const item = canvasItemsByRedraw.get(f);
        if (item) {
          if (item.destroyed || !item.hasDrawn) return;
          if (isItemVisible(item)) {
            item.dirty = false;
            item.drawNow();
          } else {
            item.dirty = true;
          }
        } else {
          f();
        }
      } catch (err) {
        console.error('Redraw error:', err);
      }
    });
  }

  function themeChanged() {
    readColors();
    redrawAllVisibleOrMarkDirty();
  }

  window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', themeChanged);
  new MutationObserver(themeChanged).observe(root, { attributes: true, attributeFilter: ['data-theme'] });
  if (document.fonts && document.fonts.ready) {
    document.fonts.ready.then(() => redrawAllVisibleOrMarkDirty());
  }

  /* ---------- Math & Systems Utilities ---------- */
  OS.clamp = (x, a, b) => Math.max(a, Math.min(b, x));
  OS.lerp = (a, b, t) => a + (b - a) * t;
  OS.ease = (t) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);

  OS.rgba = function (hex, a) {
    let h = String(hex).replace('#', '');
    if (h.length === 3) h = h.split('').map((c) => c + c).join('');
    const n = parseInt(h, 16);
    if (Number.isNaN(n)) return hex;
    return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${a})`;
  };

  OS.mix = function (hexA, hexB, t) {
    const pa = parseInt(hexA.replace('#', ''), 16), pb = parseInt(hexB.replace('#', ''), 16);
    const ch = (p, s) => (p >> s) & 255;
    const m = (s) => Math.round(ch(pa, s) + (ch(pb, s) - ch(pa, s)) * t);
    return `rgb(${m(16)},${m(8)},${m(0)})`;
  };

  OS.font = function (px, kind, weight) {
    const fam = kind === 'sans' ? '"IBM Plex Sans", system-ui, sans-serif'
      : kind === 'display' ? '"Bricolage Grotesque", system-ui, sans-serif'
      : '"IBM Plex Mono", ui-monospace, Menlo, monospace';
    return `${weight || 400} ${px}px ${fam}`;
  };

  OS.fmtBytes = function (b) {
    const u = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
    let i = 0;
    while (b >= 1024 && i < u.length - 1) { b /= 1024; i++; }
    return (b >= 100 || i === 0 ? b.toFixed(0) : b >= 10 ? b.toFixed(1) : b.toFixed(2)) + ' ' + u[i];
  };

  OS.fmtHex = function (val, digits = 4) {
    return '0x' + (val >>> 0).toString(16).toUpperCase().padStart(digits, '0');
  };

  OS.fmtNs = function (ns) {
    if (ns < 1000) return `${ns.toFixed(0)} ns`;
    if (ns < 1000000) return `${(ns / 1000).toFixed(1)} µs`;
    if (ns < 1000000000) return `${(ns / 1000000).toFixed(1)} ms`;
    return `${(ns / 1000000000).toFixed(2)} s`;
  };

  /* ---------- DOM Creation Helpers ---------- */
  OS.el = function (tag, attrs, children) {
    const e = document.createElement(tag);
    if (attrs) {
      for (const k in attrs) {
        if (k === 'class') e.className = attrs[k];
        else if (k === 'text') e.textContent = attrs[k];
        else if (k === 'html') e.innerHTML = attrs[k];
        else if (k.startsWith('on')) e.addEventListener(k.slice(2), attrs[k]);
        else e.setAttribute(k, attrs[k]);
      }
    }
    if (children) {
      for (const c of [].concat(children)) {
        if (c != null) e.append(c);
      }
    }
    return e;
  };

  OS.controls = function (host) {
    const bar = OS.el('div', { class: 'controls' });
    host.appendChild(bar);
    return bar;
  };

  OS.button = function (bar, label, onClick, opts = {}) {
    const b = OS.el('button', {
      class: 'btn' + (opts.primary ? ' primary' : ''),
      type: 'button',
      text: label
    });
    b.addEventListener('click', onClick);
    bar.appendChild(b);
    return b;
  };

  let controlIdSeq = 0;
  const allocatedControlIds = new Map();

  function isControlIdInUse(id, bar) {
    const hasDomLookup = typeof document !== 'undefined' && typeof document.getElementById === 'function';
    if (hasDomLookup && document.getElementById(id)) {
      return true;
    }
    const prev = allocatedControlIds.get(id);
    if (prev) {
      if (!hasDomLookup || prev.isConnected || (bar && typeof bar.contains === 'function' && bar.contains(prev))) {
        return true;
      }
      allocatedControlIds.delete(id);
    }
    return false;
  }

  function sanitizeControlId(rawId) {
    if (rawId == null) return '';
    return String(rawId).trim().replace(/\s+/g, '-');
  }

  function resolveControlId(kind, cfg, bar) {
    const explicit = sanitizeControlId(cfg && cfg.id);
    if (explicit) {
      if (!isControlIdInUse(explicit, bar)) {
        return explicit;
      }
      let suffix = 2;
      let candidate = `${explicit}-${suffix}`;
      while (isControlIdInUse(candidate, bar)) {
        suffix += 1;
        candidate = `${explicit}-${suffix}`;
      }
      return candidate;
    }
    const slug = String((cfg && cfg.label) || '')
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, '-')
      .replace(/^-+|-+$/g, '')
      .slice(0, 32);
    const prefix = slug ? `os-ctrl-${kind}-${slug}` : `os-ctrl-${kind}`;
    let id;
    do {
      controlIdSeq += 1;
      id = `${prefix}-${controlIdSeq}`;
    } while (isControlIdInUse(id, bar));
    return id;
  }

  OS.slider = (bar, o) => {
    const cfg = o || {};
    const id = resolveControlId('slider', cfg, bar);
    const rawLabel = cfg.label != null ? String(cfg.label).trim() : '';
    const lblText = rawLabel ? (String(cfg.label).endsWith(':') ? String(cfg.label) : String(cfg.label) + ':') : '';
    const wrap = OS.el("div", { class: "ctrl-slider slider" });
    const lab = OS.el("label", { for: id, text: lblText });
    const inpAttrs = {
      type: "range",
      id: id,
      min: cfg.min,
      max: cfg.max,
      step: cfg.step || 1,
      value: cfg.value
    };
    if (!rawLabel) {
      inpAttrs["aria-label"] =
        (cfg.ariaLabel && String(cfg.ariaLabel).trim()) ||
        (cfg["aria-label"] && String(cfg["aria-label"]).trim()) ||
        "Slider control";
    }
    const inp = OS.el("input", inpAttrs);
    allocatedControlIds.set(id, inp);
    const out = OS.el("output", { for: id });
    const fmt = cfg.format || ((v) => v);
    const update = () => { out.textContent = fmt(parseFloat(inp.value)); };
    const trigger = () => {
      update();
      const val = parseFloat(inp.value);
      if (typeof cfg.onInput === "function") cfg.onInput(val);
      if (typeof cfg.onChange === "function") cfg.onChange(val);
    };
    inp.addEventListener("input", trigger);
    inp.addEventListener("change", trigger);
    update();
    wrap.append(lab, inp, out);
    bar.appendChild(wrap);
    return {
      input: inp,
      get value() { return parseFloat(inp.value); },
      set(v) { inp.value = v; trigger(); }
    };
  };

    OS.segmented = (bar, o) => {
    const wrap = OS.el("div", { class: "ctrl-segmented seg", role: "group", "aria-label": o.label || "" });
    if (o.label) {
      const lblText = o.label.endsWith(':') ? o.label : o.label + ':';
      const lab = OS.el("label", { class: "ctrl-label", text: lblText });
      wrap.appendChild(lab);
    }
    const track = OS.el("div", { class: "seg-track" });
    const options = o.options || [];
    const btns = options.map((opt) => {
      const b = OS.el("button", {
        type: "button",
        class: "btn-seg btn",
        text: opt.label,
        "aria-pressed": opt.value === o.value ? "true" : "false"
      });
      b.addEventListener("click", () => {
        set(opt.value);
        if (typeof o.onChange === "function") o.onChange(opt.value);
        if (typeof o.onInput === "function") o.onInput(opt.value);
      });
      track.appendChild(b);
      return b;
    });
    wrap.appendChild(track);
    function set(v) {
      btns.forEach((b, i) => b.setAttribute("aria-pressed", options[i] && options[i].value === v ? "true" : "false"));
    }
    bar.appendChild(wrap);
    return { set };
  };

  OS.select = function (bar, o, opts, cb) {
    if (typeof o === "string") {
      o = {
        label: o,
        options: opts || [],
        onChange: cb || (() => {}),
        value: opts && opts[0] ? opts[0].value : undefined
      };
    }
    const cfg = o || {};
    const id = resolveControlId('select', cfg, bar);
    const rawLabel = cfg.label != null ? String(cfg.label).trim() : '';
    const wrap = OS.el("span", { class: "ctrl-select select" });
    const lab = OS.el("label", { for: id, text: rawLabel ? String(cfg.label) : "" });
    const selAttrs = { id: id };
    if (!rawLabel) {
      selAttrs["aria-label"] =
        (cfg.ariaLabel && String(cfg.ariaLabel).trim()) ||
        (cfg["aria-label"] && String(cfg["aria-label"]).trim()) ||
        "Select option";
    }
    const sel = OS.el("select", selAttrs);
    allocatedControlIds.set(id, sel);
    (cfg.options || []).forEach((opt) => sel.appendChild(OS.el("option", { value: opt.value, text: opt.label })));
    if (cfg.value !== undefined) sel.value = cfg.value;
    const trigger = () => {
      if (typeof cfg.onChange === "function") cfg.onChange(sel.value);
      if (typeof cfg.onInput === "function") cfg.onInput(sel.value);
    };
    sel.addEventListener("change", trigger);
    wrap.append(lab, sel);
    bar.appendChild(wrap);
    return sel;
  };

  OS.readout = function (host) {
    const r = OS.el('div', { class: 'readout', 'aria-live': 'polite' });
    host.appendChild(r);
    return r;
  };

  /* ---------- High-DPI Responsive Canvas ---------- */
  function getSharedResizeObserver() {
    if (!sharedResizeObserver && typeof window.ResizeObserver === 'function') {
      sharedResizeObserver = new ResizeObserver((entries) => {
        for (const roEntry of entries) {
          const item = stageEntries.get(roEntry.target);
          if (item && !item.destroyed) {
            const boxWidth = roEntry.contentRect ? roEntry.contentRect.width : 0;
            item.onResize(boxWidth);
          }
        }
      });
    }
    return sharedResizeObserver;
  }

  function getSharedVisibilityObserver() {
    if (!sharedVisibilityObserver && typeof window.IntersectionObserver === 'function') {
      sharedVisibilityObserver = new IntersectionObserver((entries) => {
        for (const ioEntry of entries) {
          const item = visibilityEntries.get(ioEntry.target);
          if (!item || item.destroyed) continue;
          item.visibilityKnown = true;
          item.visible = ioEntry.isIntersecting;
          if (item.visible && item.dirty && item.hasDrawn) {
            item.dirty = false;
            item.drawNow();
          }
        }
      }, { threshold: 0 });
    }
    return sharedVisibilityObserver;
  }

  OS.canvas = function (host, opts) {
    const stage = OS.el('div', { class: 'stage' });
    const c = OS.el('canvas', { class: 'viz-canvas' });
    if (opts.label) {
      c.setAttribute('role', 'img');
      c.setAttribute('aria-label', opts.label);
    }
    stage.appendChild(c);
    host.appendChild(stage);

    const ctx = c.getContext('2d');
    let width = 0, height = 0;

    const scheduleFrame = typeof window.requestAnimationFrame === 'function'
      ? window.requestAnimationFrame.bind(window)
      : (cb) => setTimeout(cb, 0);
    const cancelFrame = typeof window.cancelAnimationFrame === 'function'
      ? window.cancelAnimationFrame.bind(window)
      : clearTimeout;

    const item = {
      stage,
      hasDrawn: false,
      dirty: false,
      visible: typeof window.IntersectionObserver !== 'function',
      visibilityKnown: typeof window.IntersectionObserver !== 'function',
      lastWidth: 0,
      lastHeight: 0,
      lastDpr: 0,
      lastEpoch: -1,
      pendingDraw: false,
      rafId: 0,
      destroyed: false,
      drawNow,
      onResize
    };

    function cancelPendingFrame() {
      if (item.rafId) {
        cancelFrame(item.rafId);
        item.rafId = 0;
      }
      item.pendingDraw = false;
    }

    function drawNow(observedWidth) {
      if (item.destroyed) return;
      cancelPendingFrame();
      const rawW = (typeof observedWidth === 'number' && observedWidth > 0)
        ? observedWidth
        : stage.getBoundingClientRect().width;
      const w = Math.max(260, Math.floor(rawW));
      const h = typeof opts.height === 'function' ? opts.height(w) : (opts.height || 260);
      const dpr = Math.min(window.devicePixelRatio || 1, 3.0);

      const targetW = Math.floor(w * dpr);
      const targetH = Math.floor(h * dpr);
      if (width !== w || height !== h || c.width !== targetW || c.height !== targetH) {
        width = w;
        height = h;
        c.width = targetW;
        c.height = targetH;
        c.style.width = '100%';
        c.style.height = h + 'px';
        c.style.display = 'block';
      }

      item.lastWidth = w;
      item.lastHeight = h;
      item.lastDpr = dpr;
      item.lastEpoch = redrawEpoch;
      item.hasDrawn = true;
      item.dirty = false;

      ctx.save();
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, h);
      const drawFn = opts.draw || opts.render || (() => {});
      drawFn(ctx, w, h);
      ctx.restore();
    }

    function scheduleInitialDraw() {
      if (item.destroyed || item.pendingDraw) return;
      item.pendingDraw = true;
      item.rafId = scheduleFrame(() => {
        item.rafId = 0;
        if (!item.pendingDraw || item.destroyed) return;
        item.pendingDraw = false;
        drawNow();
      });
    }

    function onResize(boxWidth) {
      if (item.destroyed) return;
      const rawW = (typeof boxWidth === 'number' && boxWidth > 0)
        ? boxWidth
        : stage.getBoundingClientRect().width;
      const w = Math.max(260, Math.floor(rawW));
      const h = typeof opts.height === 'function' ? opts.height(w) : (opts.height || 260);
      const dpr = Math.min(window.devicePixelRatio || 1, 3.0);

      if (
        item.hasDrawn &&
        !item.dirty &&
        item.lastWidth === w &&
        item.lastHeight === h &&
        item.lastDpr === dpr &&
        item.lastEpoch === redrawEpoch
      ) {
        return;
      }

      if (item.hasDrawn && !isItemVisible(item)) {
        item.dirty = true;
        return;
      }

      drawNow(w);
    }

    function redraw() {
      if (item.destroyed) return;
      if (mountingDepth > 0 && !item.hasDrawn) {
        scheduleInitialDraw();
        return;
      }
      drawNow();
    }

    const ro = getSharedResizeObserver();
    if (ro) {
      stageEntries.set(stage, item);
      ro.observe(stage);
    } else {
      scheduleInitialDraw();
    }

    const vo = getSharedVisibilityObserver();
    if (vo) {
      visibilityEntries.set(stage, item);
      vo.observe(stage);
    }

    canvasItemsByRedraw.set(redraw, item);
    OS.redraws.add(redraw);

    return {
      canvas: c,
      stage,
      redraw,
      destroy: () => {
        item.destroyed = true;
        cancelPendingFrame();
        if (sharedResizeObserver) sharedResizeObserver.unobserve(stage);
        stageEntries.delete(stage);
        if (sharedVisibilityObserver) sharedVisibilityObserver.unobserve(stage);
        visibilityEntries.delete(stage);
        canvasItemsByRedraw.delete(redraw);
        OS.redraws.delete(redraw);
      }
    };
  };

  /* ---------- Registration & Bootstrapping ---------- */
  OS.register = function (name, mountFn) {
    OS.registry[name] = mountFn;
  };

  OS.boot = function () {
    // 1. Mount hero/first visualizer eagerly and lazy-mount offscreen visualizers
    const figures = Array.from(document.querySelectorAll('figure[data-viz]'));
    const mountFigure = (fig) => {
      if (!fig || fig.getAttribute('data-viz-mounted') === 'true') return;
      fig.setAttribute('data-viz-mounted', 'true');
      const name = fig.getAttribute('data-viz');
      const mount = OS.registry[name];
      if (!mount) {
        console.warn(`Visualizer "${name}" not registered.`);
        return;
      }
      const body = OS.el('div', { class: 'viz-body' });
      fig.insertBefore(body, fig.querySelector('figcaption'));
      mountingDepth += 1;
      try {
        mount(body, fig);
      } catch (err) {
        console.error(`Error mounting visualizer "${name}":`, err);
        body.appendChild(OS.el('div', { class: 'callout danger', text: `Failed to load simulator: ${err.message}` }));
      } finally {
        mountingDepth -= 1;
      }
    };

    if (figures.length) {
      if (typeof window.IntersectionObserver === 'function') {
        const eagerFig = figures.find((fig) => fig.classList.contains('viz-hero')) || figures[0];
        mountFigure(eagerFig);

        if (!document.querySelector('figure[data-viz] canvas')) {
          for (const fig of figures) {
            if (fig.getAttribute('data-viz-mounted') === 'true') continue;
            mountFigure(fig);
            if (document.querySelector('figure[data-viz] canvas')) break;
          }
        }

        const lazyFigures = figures.filter((fig) => fig.getAttribute('data-viz-mounted') !== 'true');
        if (lazyFigures.length) {
          const mountObserver = new IntersectionObserver((entries) => {
            entries.forEach((entry) => {
              if (entry.isIntersecting) {
                const fig = entry.target;
                mountObserver.unobserve(fig);
                mountFigure(fig);
              }
            });
          }, { rootMargin: '600px 0px' });

          lazyFigures.forEach((fig) => mountObserver.observe(fig));
        }
      } else {
        figures.forEach(mountFigure);
      }
    }

    // 2. Setup Theme Switcher
    const toggle = document.getElementById('theme-toggle');
    if (toggle) {
      const getIsDark = () => root.getAttribute('data-theme') === 'dark' ||
        (!root.getAttribute('data-theme') && window.matchMedia('(prefers-color-scheme: dark)').matches);
      const syncToggleLabel = () => {
        const dark = getIsDark();
        toggle.textContent = dark ? 'Light' : 'Dark';
        toggle.setAttribute('aria-pressed', dark ? 'true' : 'false');
        toggle.setAttribute('aria-label', dark ? 'Switch to light theme' : 'Switch to dark theme');
      };
      const saved = localStorage.getItem('os-theme');
      if (saved && root.getAttribute('data-theme') !== saved) {
        root.setAttribute('data-theme', saved);
      }
      syncToggleLabel();
      toggle.addEventListener('click', () => {
        const next = getIsDark() ? 'light' : 'dark';
        root.setAttribute('data-theme', next);
        localStorage.setItem('os-theme', next);
        syncToggleLabel();
      });
    }

    // 2b. Reading Progress Bar Fallback (only when CSS scroll-timeline is unsupported)
    const progressEl = document.getElementById('scroll-progress');
    const supportsScrollTimeline = window.CSS && CSS.supports && CSS.supports('animation-timeline', 'scroll()');
    if (progressEl && !supportsScrollTimeline && !OS.reduced) {
      let ticking = false;
      const updateProgress = () => {
        const scrollable = Math.max(1, document.documentElement.scrollHeight - window.innerHeight);
        const pct = OS.clamp(window.scrollY / scrollable, 0, 1);
        progressEl.style.transform = `scaleX(${pct})`;
        ticking = false;
      };
      window.addEventListener('scroll', () => {
        if (!ticking) {
          ticking = true;
          window.requestAnimationFrame(updateProgress);
        }
      }, { passive: true });
      updateProgress();
    }

    // 3. Setup Table of Contents (Mobile Collapse + Scrollspy)
    const chapters = document.querySelectorAll('.chapter, .part-head');
    const tocDetails = document.querySelector('.toc-details');
    const tocLinks = document.querySelectorAll('.toc-list a');

    if (tocDetails) {
      const mobileTocMq = window.matchMedia('(max-width: 980px)');
      let userOpenedMobileToc = false;

      const syncTocOpen = (e) => {
        tocDetails.open = e.matches ? userOpenedMobileToc : true;
      };
      syncTocOpen(mobileTocMq);

      tocDetails.addEventListener('toggle', () => {
        if (mobileTocMq.matches) {
          userOpenedMobileToc = tocDetails.open;
        }
      });

      if (typeof mobileTocMq.addEventListener === 'function') {
        mobileTocMq.addEventListener('change', syncTocOpen);
      } else if (typeof mobileTocMq.addListener === 'function') {
        mobileTocMq.addListener(syncTocOpen);
      }

      const summary = tocDetails.querySelector(':scope > summary');
      if (summary && tocLinks.length && !summary.querySelector('.toc-count')) {
        const countEl = OS.el('span', {
          class: 'toc-count',
          text: `${tocLinks.length} chapter${tocLinks.length === 1 ? '' : 's'}`
        });
        summary.appendChild(countEl);
      }

      tocLinks.forEach((link) => {
        link.addEventListener('click', () => {
          if (mobileTocMq.matches) {
            userOpenedMobileToc = false;
            tocDetails.open = false;
          }
        });
      });
    }

    if ('IntersectionObserver' in window && chapters.length && tocLinks.length) {
      const observer = new IntersectionObserver((entries) => {
        entries.forEach((entry) => {
          if (entry.isIntersecting) {
            const id = entry.target.id;
            tocLinks.forEach((link) => {
              if (link.getAttribute('href') === '#' + id) {
                link.classList.add('active');
              } else {
                link.classList.remove('active');
              }
            });
          }
        });
      }, { rootMargin: '-15% 0px -75% 0px' });

      chapters.forEach((ch) => observer.observe(ch));
    }

    // 4. Render LaTeX Math with KaTeX
    const renderMath = () => {
      if (typeof window.renderMathInElement === 'function') {
        window.renderMathInElement(document.body, {
          delimiters: [
            { left: '$$', right: '$$', display: true },
            { left: '$', right: '$', display: false }
          ],
          throwOnError: false
        });
      }
    };
    if (typeof window.renderMathInElement === 'function') {
      renderMath();
    } else if (typeof window.addEventListener === 'function') {
      window.addEventListener('load', renderMath);
    }
  };

})();

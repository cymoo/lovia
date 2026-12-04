// Mermaid diagram rendering + a fullscreen zoom/pan viewer.
//
// Diagrams are always drawn with mermaid's *light* theme onto a fixed light
// "paper" surface (see `.lv-mermaid-diagram` / `.lv-mermaid-sheet` in styles.css),
// even when the app is in dark mode. mermaid's dark theme needs per-diagram
// colour micromanagement to stay legible; a light surface sidesteps all of it
// and reads like an embedded figure. `mermaid` is a global from the vendored
// script, injected on the first diagram: 2.6 MB most pages never need.

import { icon } from '../ui/icons.js';
import { loadVendorScript } from './vendor-script.js';

const MERMAID_FILE = 'vendor/mermaid.min.js';
// Pinned like the template's <script> tags (tests/web/test_vendor_integrity.py).
const MERMAID_SRI = 'sha384-zkWMJO4sgpPUzyuOgDx8HB/K55glbAwajEpk1Go2NWRuPkPA/wIhoEJTuSkmOYrV';
const BLOCKS = 'pre > code.language-mermaid';

const FONT =
  '-apple-system, BlinkMacSystemFont, "Segoe UI", system-ui, sans-serif';
const EXPAND_ICON = icon('maximize-2', { size: 14 });
const CLOSE_ICON = icon('x', { size: 16 });

const _cache = new Map(); // diagram source -> rendered SVG
const _pending = new Map(); // diagram source -> in-flight render (SVG, or null if invalid)
let _seq = 0;
let _ready = false;
// A failed load is not retried: a streaming bubble calls renderMermaid on
// every flush, and each retry would be another request. Its blocks stay code.
let _unavailable = false;
/** @type {WeakSet<Element>} containers that render once mermaid arrives */
const _waiting = new WeakSet();

function ensureMermaid() {
  if (typeof mermaid === 'undefined') return false;
  if (!_ready) {
    mermaid.initialize({
      startOnLoad: false,
      securityLevel: 'strict', // diagram text is untrusted (no scripts / click handlers)
      theme: 'default',
      fontFamily: FONT,
    });
    // Delegated, not per-figure: a cloned figure (the Files reader mirrors its
    // viewer) carries no listeners of its own and must still expand.
    document.addEventListener('click', (e) => {
      const fig = e.target instanceof Element ? e.target.closest('figure.lv-mermaid-diagram') : null;
      if (fig) openLightbox(fig);
    });
    _ready = true;
  }
  return true;
}

// figure > <svg> + expand button; clicks on either reach the listener above.
function makeFigure(src, svg) {
  const fig = document.createElement('figure');
  fig.className = 'lv-mermaid-diagram';
  fig.dataset.mermaidSrc = src;
  fig.innerHTML = svg;
  const expand = document.createElement('button');
  expand.type = 'button';
  expand.className = 'lv-mermaid-expand';
  expand.title = 'Expand (zoom & pan)';
  expand.setAttribute('aria-label', 'Expand diagram');
  expand.innerHTML = EXPAND_ICON;
  fig.appendChild(expand);
  return fig;
}

function swapDiagram(pre, svg) {
  if (!pre || !pre.isConnected) return;
  pre.replaceWith(makeFigure(pre.querySelector('code')?.textContent?.trim() || '', svg));
}

// One render per source, shared by every container waiting on it — the same
// diagram can sit in two places at once (the Files viewer and its reader copy).
function renderSvg(src) {
  let p = _pending.get(src);
  if (!p) {
    // Validate first: while streaming, the fenced block may not be closed yet.
    p = mermaid
      .parse(src, { suppressErrors: true })
      .then((ok) => {
        if (!ok) return null; // incomplete or invalid — retry on a later call
        return mermaid.render(`lovia-mmd-${++_seq}`, src).then(({ svg }) => {
          _cache.set(src, svg);
          return svg;
        });
      })
      .catch(() => null) // unparseable diagram: leave the raw code block visible
      .finally(() => _pending.delete(src));
    _pending.set(src, p);
  }
  return p;
}

/**
 * Replace every ```mermaid code block inside `container` with a rendered diagram.
 * Safe to call repeatedly (e.g. on each streaming flush): a known diagram swaps
 * in synchronously from cache, and an incomplete block is left as-is.
 * @param {Element} container
 */
export function renderMermaid(container) {
  if (_unavailable || !container.querySelector(BLOCKS)) return;
  if (!ensureMermaid()) {
    if (_waiting.has(container)) return;
    _waiting.add(container);
    loadVendorScript(MERMAID_FILE, MERMAID_SRI, 'mermaid').then(
      () => {
        _waiting.delete(container);
        renderMermaid(container);
      },
      () => {
        _unavailable = true;
      },
    );
    return;
  }
  container.querySelectorAll(BLOCKS).forEach((code) => {
    const pre = code.parentElement;
    const src = (code.textContent || '').trim();
    if (!src) return;
    const cached = _cache.get(src);
    if (cached) {
      swapDiagram(pre, cached); // synchronous: no flicker for a known diagram
      return;
    }
    renderSvg(src).then((svg) => {
      if (!svg) return;
      // A newer streaming flush may have replaced the original <pre>, so
      // swap whichever live block currently holds this source.
      container.querySelectorAll(BLOCKS).forEach((c) => {
        if ((c.textContent || '').trim() === src) swapDiagram(c.parentElement, svg);
      });
    });
  });
}

// ---- Fullscreen viewer (wheel-zoom, drag-pan, buttons) ------------------
// Large/complex diagrams render tiny in the chat column; this is where you
// actually read them.
function naturalSize(svg) {
  const vb = svg.getAttribute('viewBox');
  if (vb) {
    const p = vb.split(/[\s,]+/).map(Number);
    if (p.length === 4 && p[2] > 0 && p[3] > 0) return { w: p[2], h: p[3] };
  }
  const r = svg.getBoundingClientRect();
  return { w: r.width || 640, h: r.height || 480 };
}

function openLightbox(fig) {
  const svgEl = fig.querySelector(':scope > svg'); // not the expand button's icon
  if (!svgEl) return;

  const { w: natW, h: natH } = naturalSize(svgEl);
  const clone = svgEl.cloneNode(true);
  clone.removeAttribute('style'); // drop mermaid's max-width so it can scale freely
  clone.style.width = `${natW}px`;
  clone.style.height = `${natH}px`;
  clone.style.display = 'block';

  const sheet = document.createElement('div'); // light "paper" the diagram sits on
  sheet.className = 'lv-mermaid-sheet';
  sheet.style.transformOrigin = '0 0';
  sheet.appendChild(clone);

  // A modal <dialog>: it stacks above another one (the Files reader), and
  // everything that yields Escape to an open dialog yields it here too.
  const overlay = document.createElement('dialog');
  overlay.className = 'lv-mermaid-lightbox';
  const stage = document.createElement('div');
  stage.className = 'lv-mermaid-lightbox-stage';
  stage.appendChild(sheet);
  overlay.appendChild(stage);

  let scale = 1, tx = 0, ty = 0;
  const apply = () => { sheet.style.transform = `translate(${tx}px, ${ty}px) scale(${scale})`; };
  const zoomAt = (factor, cx, cy) => {
    const ns = Math.min(8, Math.max(0.1, scale * factor));
    tx = cx - (cx - tx) * (ns / scale); // keep the point under the cursor fixed
    ty = cy - (cy - ty) * (ns / scale);
    scale = ns;
    apply();
  };
  const center = () => {
    const r = stage.getBoundingClientRect();
    return [r.width / 2, r.height / 2];
  };
  const fit = () => {
    const r = stage.getBoundingClientRect();
    const sw = sheet.offsetWidth || natW;
    const sh = sheet.offsetHeight || natH;
    scale = Math.min((r.width - 48) / sw, (r.height - 48) / sh, 6) || 1;
    if (scale <= 0) scale = 1;
    tx = (r.width - sw * scale) / 2;
    ty = (r.height - sh * scale) / 2;
    apply();
  };

  const bar = document.createElement('div');
  bar.className = 'lv-mermaid-lightbox-bar';
  const mk = (label, title, fn) => {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'lv-mermaid-lightbox-btn';
    b.title = title;
    b.setAttribute('aria-label', title);
    b.innerHTML = label;
    b.addEventListener('click', (e) => { e.stopPropagation(); fn(); });
    return b;
  };
  bar.appendChild(mk(icon('minus', { size: 16 }), 'Zoom out', () => { const [x, y] = center(); zoomAt(1 / 1.25, x, y); }));
  bar.appendChild(mk('Fit', 'Reset / fit', fit));
  bar.appendChild(mk(icon('plus', { size: 16 }), 'Zoom in', () => { const [x, y] = center(); zoomAt(1.25, x, y); }));
  bar.appendChild(mk(CLOSE_ICON, 'Close', close));
  overlay.appendChild(bar);

  stage.addEventListener('wheel', (e) => {
    e.preventDefault();
    const r = stage.getBoundingClientRect();
    zoomAt(e.deltaY < 0 ? 1.12 : 1 / 1.12, e.clientX - r.left, e.clientY - r.top);
  }, { passive: false });

  let dragging = false, ox = 0, oy = 0;
  // A press that starts on the scrim and releases without panning is a
  // backdrop click: it dismisses, like every other modal. Panning the view
  // from the scrim must not, hence the movement slop.
  let pressedOnScrim = false, px = 0, py = 0, panned = false;
  stage.addEventListener('pointerdown', (e) => {
    e.preventDefault(); // panning, not selecting the diagram's text
    dragging = true; ox = e.clientX - tx; oy = e.clientY - ty;
    pressedOnScrim = !(e.target instanceof Node && sheet.contains(e.target)); panned = false;
    px = e.clientX; py = e.clientY;
    stage.setPointerCapture(e.pointerId); stage.classList.add('lv-grabbing');
  });
  stage.addEventListener('pointermove', (e) => {
    if (!dragging) return;
    if (Math.abs(e.clientX - px) > 4 || Math.abs(e.clientY - py) > 4) panned = true;
    tx = e.clientX - ox; ty = e.clientY - oy; apply();
  });
  const endDrag = () => { dragging = false; stage.classList.remove('lv-grabbing'); };
  stage.addEventListener('pointerup', () => {
    endDrag();
    if (pressedOnScrim && !panned) close();
  });
  stage.addEventListener('pointercancel', endDrag);

  overlay.addEventListener('keydown', (e) => { // Escape is the dialog's own
    if (e.key === '+' || e.key === '=') { const [x, y] = center(); zoomAt(1.25, x, y); }
    else if (e.key === '-' || e.key === '_') { const [x, y] = center(); zoomAt(1 / 1.25, x, y); }
    else if (e.key === '0') fit();
  });
  function close() {
    overlay.close();
  }
  overlay.addEventListener('close', () => overlay.remove());

  document.body.appendChild(overlay);
  overlay.showModal();
  requestAnimationFrame(fit); // size known only once the stage is laid out
}

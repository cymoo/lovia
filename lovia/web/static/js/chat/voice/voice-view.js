// Voice input's controls in the composer, with Preact: the microphone
// (before Stop), the strip that stands in for the composer's tools while a
// take is on screen, and ✓, ↑, Retry and Restore (after Send). Three places
// in the bar, so three containers of their own. voice.js decides what they
// show (voice-take.js) and draws again on every change; the meter is a
// canvas it paints itself (paintWave).
import { render } from '../../../vendor/preact.js';
import { glyph } from '../../ui/glyph.js';
import { cls } from '../../ui/form-view.js';
import { t } from '../../core/i18n.js';
import { html } from '../../ui/preact-html.js';

/**
 * @typedef {object} VoiceView
 * @property {ReturnType<typeof import('./voice-take.js').takeFace>} face
 * @property {{ text: string, warn: boolean }} clock
 */

/**
 * @typedef {object} VoiceActions
 * @property {(e: MouseEvent) => void} micClick
 * @property {(e: PointerEvent) => void} micDown
 * @property {() => void} cancel
 * @property {(e: MouseEvent) => void} done
 * @property {(e: MouseEvent) => void} send
 * @property {() => void} retry
 * @property {() => void} restore
 */

/** @typedef {{ mic: HTMLElement, strip: HTMLElement, end: HTMLElement }} VoiceRoots */

/**
 * A round icon button.
 * @param {{ cls: string, icon: string, label: string, hidden?: boolean,
 *   onClick: (e: MouseEvent) => void, onKeyDown?: (e: KeyboardEvent) => void,
 *   onPointerDown?: (e: PointerEvent) => void, onContextMenu?: (e: Event) => void }} props
 */
function IconButton(props) {
  return html`
    <button
      type="button"
      class=${props.cls}
      title=${props.label}
      aria-label=${props.label}
      hidden=${props.hidden}
      onClick=${props.onClick}
      onKeyDown=${props.onKeyDown}
      onPointerDown=${props.onPointerDown}
      onContextMenu=${props.onContextMenu}
    >
      ${glyph(props.icon, 18, { stroke: 2 })}
    </button>
  `;
}

/** Enter held down on the microphone repeats onto ✓, which took the focus. @param {KeyboardEvent} e */
function noRepeat(e) {
  if (e.repeat && (e.key === 'Enter' || e.key === ' ')) e.preventDefault();
}

/** @param {{ on: VoiceActions }} props */
function Mic({ on }) {
  return html`
    <${IconButton}
      cls="lv-voice-mic"
      icon="mic"
      label=${t('voice.mic')}
      onClick=${on.micClick}
      onPointerDown=${on.micDown}
      onContextMenu=${(/** @type {Event} */ e) => e.preventDefault()}
    />
  `;
}

/** @param {{ view: VoiceView, on: VoiceActions }} props */
function Strip({ view, on }) {
  const { face, clock } = view;
  return html`
    <div class="lv-voice-strip" role="status">
      <${IconButton}
        cls="lv-voice-btn"
        icon="x"
        label=${t('voice.cancel')}
        hidden=${!face.cancel}
        onClick=${on.cancel}
      />
      <canvas
        class="lv-voice-wave"
        aria-hidden="true"
        hidden=${!face.recording}
      ></canvas>
      <span
        class=${cls('lv-voice-label', face.label.error && 'lv-voice-error')}
        hidden=${!face.label.shown}
      >
        ${face.label.text}
      </span>
      <span
        class=${cls('lv-voice-clock', clock.warn && 'lv-voice-warn')}
        hidden=${!face.recording}
      >
        ${clock.text}
      </span>
    </div>
  `;
}

/** @param {{ view: VoiceView, on: VoiceActions }} props */
function End({ view, on }) {
  const { face } = view;
  return html`
    <${IconButton}
      cls="lv-voice-btn lv-voice-done"
      icon="check"
      label=${t('voice.done')}
      hidden=${!face.recording}
      onClick=${on.done}
      onKeyDown=${noRepeat}
    />
    <${IconButton}
      cls="lv-btn-send lv-voice-send"
      icon="arrow-up"
      label=${t('voice.send')}
      hidden=${!face.recording}
      onClick=${on.send}
      onKeyDown=${noRepeat}
    />
    <button
      type="button"
      class="lv-btn lv-btn-ghost lv-voice-retry"
      hidden=${!face.retry}
      onClick=${on.retry}
    >
      ${t('voice.retry')}
    </button>
    <button
      type="button"
      class="lv-btn lv-btn-ghost lv-voice-restore"
      hidden=${!face.restore}
      onClick=${on.restore}
    >
      ${t('voice.restore')}
    </button>
  `;
}

/**
 * Draw the controls into their containers, and mark the composer form with
 * the take's phase for the stylesheet. `view` null: take them out.
 * @param {HTMLElement} form #composer
 * @param {VoiceRoots} roots
 * @param {VoiceView | null} view
 * @param {VoiceActions} on
 */
export function drawVoice(form, roots, view, on) {
  const phase = view?.face.phase;
  if (phase) form.dataset.voice = phase;
  else delete form.dataset.voice;
  render(view && html`<${Mic} on=${on} />`, roots.mic);
  render(view && html`<${Strip} view=${view} on=${on} />`, roots.strip);
  render(view && html`<${End} view=${view} on=${on} />`, roots.end);
}

/**
 * Paint the meter: the recent levels as bars, newest on the right.
 * @param {HTMLCanvasElement} wave
 * @param {number[]} levels
 */
export function paintWave(wave, levels) {
  const dpr = window.devicePixelRatio || 1;
  const w = wave.clientWidth;
  const h = wave.clientHeight;
  if (!w || !h) return;
  if (wave.width !== w * dpr || wave.height !== h * dpr) {
    wave.width = w * dpr;
    wave.height = h * dpr;
  }
  const g = wave.getContext('2d');
  if (!g) return;
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, w, h);
  g.fillStyle = getComputedStyle(wave).color;
  const step = 5;
  const count = Math.floor(w / step);
  const recent = levels.slice(-count);
  recent.forEach((level, i) => {
    const bar = Math.max(2, level * h);
    const x = w - (recent.length - i) * step;
    g.fillRect(x, (h - bar) / 2, 3, bar);
  });
}

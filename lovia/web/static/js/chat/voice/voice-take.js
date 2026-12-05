// voice-take.js — what voice input's controls show for a take, as plain
// functions. No DOM: voice.js calls these, and so do the unit tests.

/** @typedef {(key: string, vars?: Record<string, unknown>) => string} Translate */

/**
 * What the controls show for the take on screen (null: none). While one is
 * on screen its strip stands in for the composer's tools (the stylesheet,
 * by the form's data-voice).
 * @param {{ phase: string, error?: string, retry?: boolean } | null} take
 * @param {Translate} t
 */
export function takeFace(take, t) {
  const phase = take?.phase ?? null;
  const recording = phase === 'recording';
  return {
    phase,
    cancel: phase !== 'dropped',
    recording, // the meter, the clock, ✓ and ↑
    retry: phase === 'failed' && !!take?.retry,
    restore: phase === 'dropped',
    label: {
      shown: !!phase && !recording,
      text:
        phase === 'failed'
          ? (take?.error ?? '')
          : phase
            ? t({ asking: 'voice.asking', working: 'voice.working', dropped: 'voice.dropped' }[phase] ?? '')
            : '',
      error: phase === 'failed',
    },
  };
}

/** m:ss. @param {number} seconds */
export function clockText(seconds) {
  const s = Math.max(0, Math.floor(seconds));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}

/**
 * The clock `seconds` into a take that may last `max`: it counts down over
 * the last `warn` seconds.
 * @param {number} seconds
 * @param {number} max
 * @param {number} warn
 */
export function clockFace(seconds, max, warn) {
  const late = seconds >= max - warn;
  return { text: late ? `-${clockText(max - seconds + 1)}` : clockText(seconds), warn: late };
}

/**
 * Why the microphone could not be opened, from the browser's error.
 * @param {any} err
 * @param {Translate} t
 */
export function micError(err, t) {
  const name = err?.name;
  if (name === 'NotAllowedError' || name === 'SecurityError') return t('voice.denied');
  if (name === 'NotFoundError' || name === 'OverconstrainedError') return t('voice.noDevice');
  if (name === 'NotReadableError') return t('voice.micBusy');
  return t('voice.micFailed', { reason: err?.message || name || '' });
}

/**
 * Whether a click on ✓ or ↑ was meant. On touch, the click of the very tap
 * that began the take is hit-tested when the finger lifts — and lands there,
 * where the microphone was. A click from the keyboard is always meant: no
 * click count and no pointer type (a touch click has no count either; an
 * older Safari's has no type).
 * @param {{ detail: number, pointerType?: string }} e
 * @param {number} sinceRelease Milliseconds since the pointer that began a take came up.
 */
export function meantClick(e, sinceRelease) {
  return (e.detail === 0 && !e.pointerType) || sinceRelease > 350;
}

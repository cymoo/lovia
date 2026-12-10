// voice.js — voice input: record a take, have the server transcribe it, put
// the text in the composer.
//
// Loaded only where the server can transcribe (main.js, on
// features.transcription), and the rest of the page does not know it exists:
// it reaches the composer through its general exports (composer.js's
// insertText, composerChat and gateSend, composer-drafts.js's appendDraft),
// draws its own controls
// (voice-view.js, from voice-take.js's decisions), and marks the composer
// form with data-voice for the stylesheet. Nothing imports it.
//
// A take is 'asking' (for the microphone) → 'recording' → 'working'
// (converting and transcribing) → gone, or 'failed' / 'dropped' on the way.
// It belongs to the chat it began in, by id. One take records at a time; a
// chat keeps at most one that is working, failed or dropped.

import { api } from '../../core/api.js';
import { composerChat, gateSend, insertText } from '../composer/composer.js';
import { appendDraft } from '../composer/composer-drafts.js';
import { t } from '../../core/i18n.js';
import { lovia } from '../../core/lovia.js';
import { store } from '../../core/store.js';
import { toast } from '../../ui/toast.js';
import { SILENCE_DB, captureBlocked, startCapture, toWav } from './voice-recorder.js';
import { clockFace, meantClick, micError, takeFace } from './voice-take.js';
import { drawVoice, paintWave } from './voice-view.js';

// A press this long is "hold to talk": letting go ends the take. Shorter is
// a tap, and the take runs until ✓.
const HOLD_MS = 400;
// A slip of the finger, not a take.
const MIN_SECONDS = 0.3;
const MAX_SECONDS = 300;
// The service's own limit where the server knows one (enable()), else ours.
let maxSeconds = MAX_SECONDS;
// The clock counts down over the last stretch.
const WARN_SECONDS = 30;
// How long a cancelled take can still be brought back.
const RESTORE_MS = 5000;
const TICK_MS = 100;

/**
 * @typedef {object} Take
 * @property {string} chat The chat it began in (composerChat).
 * @property {'asking' | 'recording' | 'working' | 'failed' | 'dropped'} phase
 * @property {boolean} send Send once the text is in — ↑, not ✓.
 * @property {import('./voice-recorder.js').Capture} [capture]
 * @property {Promise<Blob>} [recorded] What the recorder kept, once it stops.
 * @property {Blob} [wav]
 * @property {AbortController} [abort]
 * @property {object} [run] The attempt in flight; a later one, or a cancel, replaces it.
 * @property {string} [error]
 * @property {boolean} [retry] Whether trying again could help.
 * @property {ReturnType<typeof setTimeout>} [timer]
 */

/** @type {Take | null} */
let live = null; // asking or recording
/** @type {Map<string, Take>} */
const kept = new Map(); // working, failed or dropped, by chat
/** The press that began the live take, while it is still down. @type {{ at: number, by: 'key' | 'pointer' } | null} */
let press = null;
/** When the pointer that began a take last came up (performance.now()). */
let pressEnded = -Infinity;
/** @type {ReturnType<typeof setInterval> | undefined} */
let ticker;
/** @type {number[]} */
let levels = [];
/** @type {(() => void)[]} */
let teardown = [];
/** The controls' containers, while voice is on. @type {import('./voice-view.js').VoiceRoots | null} */
let roots = null;
/** What the clock last said: it moves only while a take records. */
let clock = { text: '', warn: false };

const composer = () => /** @type {HTMLFormElement | null} */ (document.getElementById('composer'));
const shown = () => live ?? kept.get(composerChat() ?? '') ?? null;
const busyElsewhere = () => !!document.querySelector('dialog[open]') || !!lovia.state.view;

// ---- controls -------------------------------------------------------------

/** Where the controls go: the microphone before Stop, the strip before the
 * bar's sending end, ✓ and the rest after Send. */
function build() {
  const end = document.querySelector('[data-part="composer-end"]');
  const bar = document.querySelector('.lv-composer-bar');
  if (!end || !bar) return null;
  const root = () => {
    const span = document.createElement('span');
    span.className = 'lv-voice-root';
    return span;
  };
  const made = { mic: root(), strip: root(), end: root() };
  end.insertBefore(made.mic, document.getElementById('stop'));
  bar.insertBefore(made.strip, end);
  end.append(made.end);
  return made;
}

/** @type {import('./voice-view.js').VoiceActions} */
const actions = {
  micClick(e) {
    if (e.detail === 0) void start(null); // the keyboard; a pointer began on pointerdown
  },
  micDown(e) {
    if (e.button !== 0) return;
    e.preventDefault(); // keep the focus where it was: this button is about to give way
    void start('pointer');
  },
  cancel: () => cancel(),
  // ✓ and ↑ appear where the microphone was: a tap that began the take may
  // land on them when it lifts (meantClick).
  done(e) {
    if (meantClick(e, performance.now() - pressEnded)) void finish(false);
  },
  send(e) {
    if (meantClick(e, performance.now() - pressEnded)) void finish(true);
  },
  retry() {
    const take = shown();
    if (take?.phase === 'failed') void work(take);
  },
  restore() {
    const take = shown();
    if (take?.phase !== 'dropped') return;
    clearTimeout(take.timer);
    void work(take);
  },
};

function render() {
  const form = composer();
  if (!roots || !form) return;
  drawVoice(form, roots, { face: takeFace(shown(), t), clock }, actions);
}

// ---- the meter and the clock ------------------------------------------------

function drawWave() {
  const wave = roots?.strip.querySelector('.lv-voice-wave');
  if (wave instanceof HTMLCanvasElement) paintWave(wave, levels);
}

function tick() {
  const take = live;
  if (!roots || take?.phase !== 'recording' || !take.capture) return;
  const seconds = (performance.now() - take.capture.startedAt) / 1000;
  if (seconds >= maxSeconds) {
    void finish(false); // into the composer, never sent: nobody chose to
    return;
  }
  clock = clockFace(seconds, maxSeconds, WARN_SECONDS);
  render();
  const level = take.capture.level();
  if (matchMedia('(prefers-reduced-motion: reduce)').matches) {
    // A level that holds still: every bar the same height, no scrolling.
    levels = new Array(200).fill(level);
  } else {
    levels.push(level);
    if (levels.length > 400) levels = levels.slice(-200);
  }
  drawWave();
}

// ---- a take's life -------------------------------------------------------------

/** @param {'key' | 'pointer' | null} by What is being held down, if anything is. */
async function start(by) {
  if (!roots || live || busyElsewhere()) return;
  const chat = composerChat({ mint: true });
  if (!chat) return;
  // A new take replaces a discarded one; one still working or failed waits.
  const prior = kept.get(chat);
  if (prior?.phase === 'dropped') forget(prior);
  else if (prior) return;
  const blocked = captureBlocked();
  if (blocked) {
    toast(t(blocked === 'insecure' ? 'voice.insecure' : 'voice.unsupported'), {
      type: 'error',
      timeout: 6000,
    });
    return;
  }
  /** @type {Take} */
  const take = { chat, phase: 'asking', send: false };
  live = take;
  press = by ? { at: performance.now(), by } : null;
  render();
  let capture;
  try {
    capture = await startCapture({
      lost: () => {
        if (live === take) void finish(false);
      },
    });
  } catch (err) {
    if (live !== take) return;
    live = press = null;
    render();
    toast(micError(err, t), { type: 'error', timeout: 6000 });
    return;
  }
  // Cancelled, or the chat was left, while the browser was still asking: a
  // late yes must not open the microphone on a page that moved on.
  if (live !== take) {
    capture.discard();
    return;
  }
  take.capture = capture;
  take.phase = 'recording';
  levels = [];
  render();
  // Enter on ✓ is "done"; the composer's own send key means the same while
  // a take records (the send gate below), so the focus needn't be guarded.
  /** @type {HTMLElement | null} */ (roots.end.querySelector('.lv-voice-done'))?.focus({
    preventScroll: true,
  });
  clearInterval(ticker);
  ticker = setInterval(tick, TICK_MS);
  tick();
}

/** The held key or pointer came up. */
function release(by) {
  if (press?.by !== by) return;
  const held = performance.now() - press.at;
  press = null;
  if (by === 'pointer') pressEnded = performance.now();
  // Let go while the browser still asks: that was a tap, and it records on.
  if (held >= HOLD_MS && live?.phase === 'recording') void finish(false);
}

/** End the recording and transcribe it. @param {boolean} send */
async function finish(send) {
  const take = live;
  if (take?.phase !== 'recording' || !take.capture) return;
  const { capture } = take;
  live = press = null;
  clearInterval(ticker);
  const seconds = (performance.now() - capture.startedAt) / 1000;
  take.capture = undefined;
  take.recorded = capture.stop();
  if (seconds < MIN_SECONDS) {
    render();
    return;
  }
  // A take cut short by leaving its chat only ever reaches the draft.
  take.send = send && take.chat === composerChat();
  await work(take);
}

/** Convert and transcribe, from the top: the first attempt, a retry, a restore. */
async function work(take) {
  const run = (take.run = {});
  const current = () => take.run === run && kept.get(take.chat) === take;
  take.phase = 'working';
  take.error = undefined;
  take.abort = new AbortController();
  kept.set(take.chat, take);
  render();
  try {
    if (!take.wav) {
      const { wav, peakDb } = await toWav(/** @type {Blob} */ (await take.recorded));
      if (!current()) return;
      if (peakDb < SILENCE_DB) {
        forget(take);
        toast(t('voice.silent'), { type: 'error', timeout: 6000 });
        return;
      }
      take.wav = wav;
    }
    const { text } = await api.transcribe(take.wav, { signal: take.abort.signal });
    if (!current()) return;
    forget(take);
    deliver(take, String(text ?? '').trim());
  } catch (err) {
    if (!current()) return;
    // A 413 that is not lovia's own (no code): a proxy in front stopped the
    // upload, and it will stop the next one just the same.
    const proxy = err?.status === 413 && !err?.code;
    take.phase = 'failed';
    take.error = proxy ? t('voice.proxyLimit') : t('voice.failed', { reason: err?.message || '' });
    take.retry = !proxy;
    // After a failure the text is looked at before it goes anywhere.
    take.send = false;
    render();
  }
}

function forget(take) {
  clearTimeout(take.timer);
  take.run = undefined;
  if (kept.get(take.chat) === take) kept.delete(take.chat);
  render();
}

function deliver(take, text) {
  if (!text) {
    toast(t('voice.empty'));
    return;
  }
  if (take.chat === composerChat()) {
    insertText(text);
    if (take.send) composer()?.requestSubmit();
    return;
  }
  const title = store.sessions.find((s) => s.id === take.chat)?.title || t('voice.newChat');
  if (appendDraft(take.chat, text)) toast(t('voice.toDraft', { title }));
  else toast(t('voice.noDraft'), { type: 'error' });
}

/** ✕ and Esc: stop, keeping the take a few seconds in case that was a slip. */
function cancel() {
  const take = shown();
  if (!take || take.phase === 'dropped') return;
  if (take === live) {
    live = press = null;
    clearInterval(ticker);
    if (!take.capture) {
      render(); // still asking: nothing was recorded
      return;
    }
    take.recorded = take.capture.stop();
    take.capture = undefined;
  }
  take.abort?.abort();
  take.run = undefined;
  take.send = false;
  take.phase = 'dropped';
  kept.set(take.chat, take);
  clearTimeout(take.timer);
  take.timer = setTimeout(() => {
    if (take.phase === 'dropped') forget(take);
  }, RESTORE_MS);
  render();
}

/** The chat or the view changed: no microphone stays open out of sight. */
function leave() {
  if (live?.phase === 'recording') void finish(false);
  else live = press = null;
  render();
}

// ---- wiring -----------------------------------------------------------------

function onKeyDown(e) {
  if (e.code === 'KeyM' && e.ctrlKey && !e.metaKey && !e.altKey && !e.shiftKey) {
    if (busyElsewhere()) return;
    // `code`, not `key`: an active input method reports key as "Process".
    // Prevented even on repeats: Edge and Firefox mute the tab on Ctrl+M.
    e.preventDefault();
    if (e.repeat) return;
    if (live?.phase === 'recording' && !press) void finish(false);
    else if (!live) void start('key');
    return;
  }
  if (e.key !== 'Escape' || e.defaultPrevented || e.isComposing) return;
  const take = shown();
  const phase = take?.phase;
  if (phase !== 'asking' && phase !== 'recording' && phase !== 'working' && phase !== 'dropped') return;
  if (document.querySelector('dialog[open]')) return;
  // Only from the composer or neutral ground: Esc pressed in a menu or a
  // search box is meant for that.
  const ae = document.activeElement;
  if (ae && ae !== document.body && !composer()?.contains(ae)) return;
  e.preventDefault();
  // A second Esc lets the discarded take go for good.
  if (take && phase === 'dropped') forget(take);
  else cancel();
}

function onKeyUp(e) {
  if (e.code === 'KeyM' || e.key === 'Control') release('key');
}

function onBeforeUnload(e) {
  const pending = live?.phase === 'recording' || [...kept.values()].some((k) => k.phase === 'working');
  if (pending) e.preventDefault();
}

/** While a take records, the send key means ✓; while it transcribes, wait. */
function sendGate() {
  const take = shown();
  if (take === live && take?.phase === 'recording') {
    void finish(false);
    return true;
  }
  return take?.phase === 'working';
}

function listen(target, type, fn, opts) {
  target.addEventListener(type, fn, opts);
  teardown.push(() => target.removeEventListener(type, fn, opts));
}

/**
 * Put the microphone in the composer. Safe to call again, which is also how
 * a changed limit arrives. `seconds`: the longest take the service accepts.
 */
export function enable(seconds) {
  // A little short of the service's limit: the clock here and the length
  // of the file it gets don't agree to the frame.
  maxSeconds = Math.min(seconds > 10 ? seconds - 3 : MAX_SECONDS, MAX_SECONDS);
  if (roots) return;
  roots = build();
  if (!roots) return;
  listen(document, 'keydown', onKeyDown);
  listen(window, 'keyup', onKeyUp);
  listen(window, 'pointerup', () => release('pointer'));
  listen(window, 'pointercancel', () => release('pointer'));
  listen(window, 'blur', () => {
    release('key');
    release('pointer');
  });
  listen(window, 'beforeunload', onBeforeUnload);
  teardown.push(
    gateSend(sendGate),
    store.on('session-switched', leave),
    store.on('new-chat', leave),
    store.on('reset-chat-view', leave),
    store.on('session-deleted', (id) => {
      // Still recording in it: there is no chat left for the text to go to.
      if (live?.chat === id) {
        live.capture?.discard();
        live = press = null;
        clearInterval(ticker);
        render();
      }
      const take = kept.get(id);
      if (take) {
        take.abort?.abort();
        forget(take);
      }
    }),
    store.on('view-changed', leave),
  );
  render();
}

/** Take it out again, dropping whatever was in flight. */
export function disable() {
  if (!roots) return;
  live?.capture?.discard();
  live = press = null;
  clearInterval(ticker);
  for (const take of kept.values()) {
    take.abort?.abort();
    clearTimeout(take.timer);
    take.run = undefined;
  }
  kept.clear();
  teardown.forEach((off) => off());
  teardown = [];
  const form = composer();
  if (form) drawVoice(form, roots, null, actions);
  Object.values(roots).forEach((el) => el.remove());
  roots = null;
  clock = { text: '', warn: false };
}

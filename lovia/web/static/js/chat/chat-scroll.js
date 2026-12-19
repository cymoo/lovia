// The transcript's scroll: following the end while a reply grows, letting go
// when the reader scrolls up, the jump-to-bottom button, and keeping the
// reader's place when "load earlier" redraws above it. chat.js calls in; this
// imports nothing of the chat's.

const STICKY_SCROLL_PX = 160;
const USER_SCROLL_PAUSE_MS = 900;

// What the reader scrolls the transcript with (a script's scrollTop is not).
const READER_SCROLLS = ['wheel', 'touchstart', 'keydown', 'pointerdown'];

/**
 * Keep the turn the reader was at where it was, over the next frames: not by
 * the height the redraw added, nor through the browser's own anchoring. An
 * assistant turn off screen counts a placeholder height (content-visibility)
 * until it is laid out, and the browser keeps the reply above the turn still
 * while it shrinks to its own. Let go once the reader scrolls.
 * @param {HTMLElement} el The transcript.
 * @param {{ turn: string, offset: number }} anchor
 */
export function holdAnchor(el, anchor) {
  const turn = el.querySelector(`.lv-turn[data-user-turn="${anchor.turn}"]`);
  if (!turn) return;
  let frames = 30; // the turns near the view lay out within a few
  const letGo = () => {
    frames = 0;
    for (const type of READER_SCROLLS) el.removeEventListener(type, letGo);
  };
  for (const type of READER_SCROLLS) el.addEventListener(type, letGo, { passive: true });
  const hold = () => {
    if (frames-- <= 0 || !turn.isConnected) return letGo();
    el.scrollTop += turn.getBoundingClientRect().top - el.getBoundingClientRect().top - anchor.offset;
    _lastScrollTop = el.scrollTop;
    requestAnimationFrame(hold);
  };
  requestAnimationFrame(hold);
}

/**
 * Bring `target` into the middle of the view (its top, if it is taller) and
 * keep it there over the next frames, as holdAnchor does, letting go once the
 * reader scrolls. The view stops following the end.
 * @param {HTMLElement} el The transcript.
 * @param {HTMLElement} target
 */
export function holdInView(el, target) {
  _pauseAutoScroll();
  _userScrollPauseUntil = 0;
  let frames = 30;
  const letGo = () => {
    frames = 0;
    for (const type of READER_SCROLLS) el.removeEventListener(type, letGo);
  };
  for (const type of READER_SCROLLS) el.addEventListener(type, letGo, { passive: true });
  const hold = () => {
    if (frames-- <= 0 || !target.isConnected) return letGo();
    const offset = Math.max(16, (el.clientHeight - target.offsetHeight) / 2);
    el.scrollTop += target.getBoundingClientRect().top - el.getBoundingClientRect().top - offset;
    _lastScrollTop = el.scrollTop;
    updateScrollButton();
    requestAnimationFrame(hold);
  };
  hold();
}

/**
 * The user turn the reader is at — the last one starting at or above the
 * view's top, else the first — and where it sits relative to that top.
 * @param {HTMLElement} el The transcript.
 * @returns {{ turn: string, offset: number } | null}
 */
export function viewAnchor(el) {
  const top = el.getBoundingClientRect().top;
  /** @type {{ turn: string, offset: number } | null} */
  let found = null;
  for (const turn of el.querySelectorAll('.lv-turn.lv-user[data-user-turn]')) {
    const offset = turn.getBoundingClientRect().top - top;
    if (found && offset > 0) break;
    found = { turn: /** @type {HTMLElement} */ (turn).dataset.userTurn ?? '', offset };
  }
  return found;
}

/**
 * The transcript is about to be swapped (a history window redraws): its
 * scroll events are the swap's, not the reader's, until swapLanded releases
 * them a frame later.
 */
export function guardSwap() {
  _programmaticScroll = true;
}

/**
 * @param {HTMLElement} transcriptEl
 * @param {boolean} stickBottom Land at the end.
 */
export function swapLanded(transcriptEl, stickBottom) {
  if (stickBottom) {
    // Land at the bottom now (content is static at this point) and record it as
    // _lastScrollTop so the swap's async scroll event reads as "no movement";
    // then release the guard next frame. Live deltas re-pin via scrollDown().
    transcriptEl.scrollTop = transcriptEl.scrollHeight;
    _lastScrollTop = transcriptEl.scrollTop;
  }
  requestAnimationFrame(() => { _programmaticScroll = false; });
}

// ---- Scroll ------------------------------------------------------------
let _stickToBottom = true;
let _programmaticScroll = false;
let _scrollFrame = null;
let _userScrollPauseUntil = 0;
let _lastScrollTop = 0;
export const scrollBtn = document.getElementById('scroll-bottom');
function _isAtBottom() {
  const el = document.getElementById('transcript');
  if (!el) return true;
  return el.scrollHeight - el.scrollTop - el.clientHeight < STICKY_SCROLL_PX;
}
function updateScrollButton() {
  scrollBtn?.classList.toggle('lv-visible', !_isAtBottom());
}
function _isUserScrollPaused() {
  return Date.now() < _userScrollPauseUntil;
}
function _pauseAutoScroll() {
  if (_scrollFrame) {
    cancelAnimationFrame(_scrollFrame);
    _scrollFrame = null;
  }
  _stickToBottom = false;
  _userScrollPauseUntil = Date.now() + USER_SCROLL_PAUSE_MS;
}
function _resumeAutoScroll() {
  _userScrollPauseUntil = 0;
  _stickToBottom = true;
  const el = document.getElementById('transcript');
  if (el) _lastScrollTop = el.scrollTop;
}
export { _resumeAutoScroll as resumeAutoScroll };
export function scrollDown() {
  if (!_stickToBottom || _isUserScrollPaused() || _scrollFrame) return;
  _scrollFrame = requestAnimationFrame(() => {
    _scrollFrame = null;
    if (!_stickToBottom || _isUserScrollPaused()) return;
    const el = document.getElementById('transcript');
    if (!el) return;
    _programmaticScroll = true;
    const landed = el.scrollHeight;
    el.scrollTop = landed;
    requestAnimationFrame(() => {
      _programmaticScroll = false;
      _lastScrollTop = el.scrollTop;
      // Against the height scrolled to, where today's is taller: a reply
      // that grew since is not the reader leaving the end.
      const end = Math.min(landed, el.scrollHeight);
      const left = end - el.scrollTop - el.clientHeight >= STICKY_SCROLL_PX;
      _stickToBottom = !_isUserScrollPaused() && !left;
      // The end moved while this was landing: go to it, however little.
      if (_stickToBottom && el.scrollHeight - el.scrollTop - el.clientHeight >= 1) scrollDown();
      else updateScrollButton();
    });
  });
}

/**
 * Go to the chat's end and follow it again: the jump button's click, and
 * `lovia.openChat(id, { latest: true })` on the chat on screen. A turn that
 * was never in view takes its real height only once scrolled to (see
 * holdAnchor), which moves the end: keep to it over the next frames, unless
 * the reader scrolls up.
 */
export function showLatest() {
  _resumeAutoScroll();
  let frames = 10;
  const keep = () => {
    scrollDown();
    if (--frames > 0 && _stickToBottom) requestAnimationFrame(keep);
  };
  keep();
}

/** Listen to the reader's scrolling and the jump button; once, where chat.js did at load. */
export function initChatScroll() {
  const transcriptEl = document.getElementById('transcript');
  transcriptEl?.addEventListener('wheel', (e) => {
    if (e.deltaY < 0) {
      _pauseAutoScroll();
    } else {
      requestAnimationFrame(() => {
        if (_isAtBottom()) _resumeAutoScroll();
      });
    }
  }, { passive: true });
  transcriptEl?.addEventListener('scroll', () => {
    if (_programmaticScroll) return;
    const current = transcriptEl.scrollTop;
    // Up, yet still at the very end: the view grew (the composer shrank — a
    // tray, the plan line or its list) and the browser refit scrollTop to it.
    // A reader scrolling up always leaves the end.
    const atEnd = transcriptEl.scrollHeight - current - transcriptEl.clientHeight < 1;
    const movedUp = current < _lastScrollTop && !atEnd;
    const movedDown = current > _lastScrollTop;
    // An event for a move already counted (it was queued when the following
    // resumed, which reads the position afresh) says nothing new.
    const still = current === _lastScrollTop;
    _lastScrollTop = current;

    if (movedUp) {
      _pauseAutoScroll();
    } else if (_isAtBottom() && (movedDown || !_isUserScrollPaused())) {
      _resumeAutoScroll();
    } else if (!still) {
      _stickToBottom = false;
    }
    updateScrollButton();
  }, { passive: true });

  scrollBtn?.addEventListener('click', showLatest);
  // Swapping the transcript's content (a new chat, another chat's history)
  // fires no scroll event: without this the button outlives the scrolled-up
  // chat it was shown for.
  if (transcriptEl) {
    new MutationObserver(updateScrollButton).observe(transcriptEl, { childList: true });
  }
}

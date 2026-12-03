// A new chat's title, asked for until the server has made it.
import { store } from '../core/store.js';
import { api } from '../core/api.js';
import { loadSessions, updateSessionTitle } from '../sidebar/sessions.js';

// ---- Title polling -----------------------------------------------------
// A new chat's title is produced by a background task on the server after the
// first turn. Poll the session list with bounded back-off until the
// provisional title is replaced, then stop. Only one poller runs at a time —
// previous unbounded pollers could pile up and churn the sidebar forever.
const _TITLE_POLL_BACKOFF_MS = [600, 800, 1500, 3000, 5000, 8000, 12000];
let _titlePollTimer = null;

export function stopTitlePolling() {
  clearTimeout(_titlePollTimer);
  _titlePollTimer = null;
}

export async function pollForTitle(sessionId) {
  stopTitlePolling();
  await loadSessions(); // surface the provisional row right away
  if (store.sessionId !== sessionId) return; // user moved on
  // Baseline to detect the replacement against. The sidebar row is the free
  // source; with a search filter hiding the row, ask the server directly.
  const provisional =
    store.sessions.find((s) => s.id === sessionId)?.title ??
    (await api.getSession(sessionId).catch(() => null))?.title ??
    null;
  let attempt = 0;

  // Keep the timer callback synchronous and swallow rejections so a failed
  // poll can never surface as an unhandled promise rejection.
  const schedule = (ms) => {
    _titlePollTimer = setTimeout(() => void tick().catch(() => {}), ms);
  };

  async function tick() {
    _titlePollTimer = null;
    if (store.sessionId !== sessionId) return;
    // Poll the session itself, not the list: immune to the sidebar filter and
    // cheap for a first-turn chat. A fetch blip counts as "not yet" so the
    // remaining back-off steps still retry.
    const current = (await api.getSession(sessionId).catch(() => null))?.title ?? null;
    if (current && current !== provisional) {
      updateSessionTitle(sessionId, current); // row (if visible) + topbar
    } else if (attempt < _TITLE_POLL_BACKOFF_MS.length) {
      schedule(_TITLE_POLL_BACKOFF_MS[attempt++]);
    }
  }

  schedule(_TITLE_POLL_BACKOFF_MS[attempt++]);
}

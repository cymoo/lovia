// What one stream on screen has seen of its run, and what its end means.
//
// chat.js opens one of these per stream (a send's runStream, a reattach's
// runReconnect) and keeps it local to that stream, so a stream that a switch
// superseded can never write into the next one's. These functions decide;
// chat.js draws. No DOM, no imports: unit-tested under node.

/**
 * @typedef {object} StreamState
 * @property {boolean} admitting From a send until the `session` frame names
 *   the run: the server is still admitting it, and a Stop waits for that.
 * @property {boolean} stopOnceAdmitted A Stop was clicked while admitting.
 * @property {string | null} runId The run the stream shows, once named: what
 *   a message queued now waits on.
 * @property {number} startedAt When the run started (epoch seconds; 0: unknown).
 * @property {boolean} turnStarted The run began a turn: its input passed the
 *   agent's input guardrails. A reattached run is past that check.
 * @property {string} lastEvent An answered run ends on `done`; an auto-chained
 *   one that broke off after a leg's `done` ends on something else.
 * @property {boolean} sawDone At least one `done` (one per auto-chained leg).
 * @property {boolean} sawSuspended The run stopped at a card or question on
 *   purpose: neither a dropped connection nor a reply to follow up on.
 * @property {string} lastReply The last turn's text that said something, for
 *   the follow-up cache signature (`message_completed` clears the drawn text
 *   long before `done`, so it can't be read off the page at the end).
 */

/**
 * @param {{ attach?: boolean, startedAt?: number }} [opts] `attach`: a stream
 *   that joins a run already admitted (a reconnect).
 * @returns {StreamState}
 */
export function openStream({ attach = false, startedAt = 0 } = {}) {
  return {
    admitting: !attach,
    stopOnceAdmitted: false,
    runId: null,
    startedAt,
    turnStarted: attach,
    lastEvent: '',
    sawDone: false,
    sawSuspended: false,
    lastReply: '',
  };
}

/**
 * Record `event` on `s` (in place).
 * @param {StreamState} s
 * @param {string} event
 * @param {any} data
 * @returns {boolean} True when a Stop clicked during admission is due now:
 *   the `session` frame registered the run, so the stop can reach it.
 */
export function noteEvent(s, event, data) {
  s.lastEvent = event;
  switch (event) {
    case 'session': {
      s.runId = data?.run_id ?? null;
      s.admitting = false;
      const due = s.stopOnceAdmitted;
      s.stopOnceAdmitted = false;
      return due;
    }
    case 'message_completed':
      if (data?.message?.content) s.lastReply = data.message.content;
      break;
    case 'suspended':
      s.sawSuspended = true;
      break;
    case 'turn_started':
      s.turnStarted = true;
      break;
    case 'done':
      s.sawDone = true;
      break;
  }
  return false;
}

/**
 * What a Stop does now. While the server admits the run there is nothing to
 * stop yet, and aborting would only detach from the run about to start: the
 * stop is held (in place) until the `session` frame (`noteEvent`).
 * @param {StreamState | null} s The stream on screen, if any.
 * @returns {'held' | 'now'}
 */
export function requestStop(s) {
  if (!s?.admitting) return 'now';
  s.stopOnceAdmitted = true;
  return 'held';
}

/**
 * @typedef {'done' | 'error' | 'cancelled' | 'detached' | 'waiting'} RunEndStatus
 */

/**
 * How a stream that stayed on screen to its end went.
 * @param {StreamState} s
 * @param {{ cancelled: boolean, readFailed: boolean, terminal: boolean }} how
 *   `cancelled`: the user's stop aborted it. `readFailed`: reading the
 *   stream itself failed (the connection broke). `terminal`: a failure was
 *   already shown (or the stream was refused or aborted).
 * @returns {{ status: RunEndStatus, failed: boolean, dropped: boolean, answered: boolean }}
 *   `failed`: it ended right after an `error` event, so the failure was
 *   terminal (a recovered tool error is followed by more events) and the
 *   next message continues the run. `dropped`: a clean end with no `done`
 *   and nothing shown — the connection dropped mid-run and the reply may be
 *   missing its tail. `answered`: the run answered, so follow-ups apply.
 */
export function streamEnd(s, { cancelled, readFailed, terminal }) {
  const failed = s.lastEvent === 'error';
  /** @type {RunEndStatus} */
  let status;
  // Order matters: an auto-chained run says `done` once per leg, so an
  // earlier leg's answer must not hide a later stop or failure.
  if (cancelled) status = 'cancelled';
  else if (readFailed) status = 'detached'; // the run may go on server-side
  else if (terminal || failed) status = 'error';
  else if (s.sawSuspended) status = 'waiting'; // answering its card resumes it
  else if (s.lastEvent === 'done') status = 'done';
  else status = 'detached'; // ended mid-run without a failure: dropped
  const dropped = !terminal && !failed && !s.sawDone && !s.sawSuspended;
  return { status, failed, dropped, answered: s.sawDone && !failed };
}

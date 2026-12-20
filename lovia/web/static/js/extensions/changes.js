// The server's extensions as this page knows them, and the changes it asked
// for. Kept outside the pane, so closing Settings loses nothing: an install
// goes on, what comes after it still starts, and a failure is still there
// when Settings opens again.
//
// The server makes one change at a time, in the background; it is the
// list's `job`, read until it ends. One that another tab began, or this page
// before a reload, is followed the same way.
import { message } from '../ui/form-view.js';
import { api } from './api.js';
import { same } from './model.js';

/** @typedef {import('./model.js').Change} Change */
/** @typedef {import('./model.js').Failure} Failure */
/** @typedef {import('./model.js').Listing} Listing */

/**
 * `error`: why the list could not be read, while there is none. `queue`: the
 * changes still to begin. `restart`: not asked, under way, or the server
 * never answered again.
 * @typedef {{ listing: Listing | null, error: string, queue: Change[],
 *   failures: Failure[], restart: '' | 'going' | 'failed' }} State
 */

const POLL_MS = 700;
const GIVE_UP = 60; // reads in a row that failed
const RESTART_POLL_MS = 500;
const RESTART_WAIT_MS = 60_000;

/** sessionStorage: set across the reload that follows a restart, so the page reopens the tab. */
export const RESTARTED_KEY = 'lovia-ext-restarted';
/** localStorage: the failed job last dismissed, as `boot/id`. */
const DISMISSED_KEY = 'lovia-ext-dismissed';

/** @type {State} */
let state = { listing: null, error: '', queue: [], failures: [], restart: '' };
/** @type {Set<(state: State) => void>} */
const watchers = new Set();
/** @type {(change: Change, failed: boolean) => void} */
let onSettled = () => {};
/** The ended jobs already dealt with, as `boot/id`. @type {Set<string>} */
const ended = new Set();
let reads = 0;
let working = false;

const sleep = (/** @type {number} */ ms) => new Promise((resolve) => setTimeout(resolve, ms));
const running = () => state.listing?.job?.state === 'running';

/** @param {Partial<State>} part */
function set(part) {
  state = { ...state, ...part };
  for (const watch of watchers) watch(state);
}

/** @param {(state: State) => void} watch Called now and after every change. @returns {() => void} */
export function subscribe(watch) {
  watchers.add(watch);
  watch(state);
  return () => void watchers.delete(watch);
}

/** @param {(change: Change, failed: boolean) => void} settled Told how each change this page followed ended. */
export function whenSettled(settled) {
  onSettled = settled;
}

/** What the server holds now; a read begun before it is out of date. @param {Partial<Listing>} part */
function holds(part) {
  reads += 1;
  if (state.listing) set({ listing: { ...state.listing, ...part } });
}

/** Read the list, and follow the job it shows. @returns {Promise<boolean>} Whether it answered. */
export async function read() {
  const turn = ++reads;
  let listing;
  try {
    listing = await api.list();
  } catch (err) {
    if (!state.listing) set({ error: message(err) });
    return false;
  }
  if (turn !== reads) return true;
  const followed = running();
  set({ listing, error: '' });
  const { job } = listing;
  const key = `${listing.boot}/${job?.id}`;
  if (job?.state === 'running') {
    void work();
  } else if (job && !ended.has(key)) {
    ended.add(key);
    if (job.state === 'failed' && localStorage.getItem(DISMISSED_KEY) !== key) fail(job);
    if (followed && job.state !== 'cancelled') onSettled(job, job.state === 'failed');
  }
  return true;
}

/** @param {Failure} failure */
function fail({ action, target, code, message: said }) {
  forget({ action, target });
  set({ failures: [...state.failures, { action, target, code, message: said }] });
}

/** @param {Change} change */
function forget(change) {
  if (state.failures.some((f) => same(f, change))) {
    set({ failures: state.failures.filter((f) => !same(f, change)) });
  }
}

/** Put a failure away, for good: the server goes on listing its last job. @param {Change} change */
export function dismiss(change) {
  const { boot, job } = state.listing ?? {};
  if (job && same(job, change)) localStorage.setItem(DISMISSED_KEY, `${boot}/${job.id}`);
  forget(change);
}

/** Ask for a change: it begins when those before it have ended. @param {Change} change */
export function ask(change) {
  forget(change);
  const all = [...state.queue, ...(running() && state.listing?.job ? [state.listing.job] : [])];
  if (all.some((c) => same(c, change))) return;
  set({ queue: [...state.queue, change] });
  void work();
}

/** Stop a change that runs, or take one that waits off the queue. @param {Change} change */
export async function cancel(change) {
  const queue = state.queue.filter((c) => !same(c, change));
  if (queue.length < state.queue.length) return set({ queue });
  const job = state.listing?.job;
  if (job && same(job, change)) await api.cancel(job.id);
  await read();
}

/** Follow the job under way, then begin the next change, until there is neither. */
async function work() {
  if (working) return;
  working = true;
  let missed = 0;
  while (running() || state.queue.length) {
    if (running()) {
      await sleep(POLL_MS);
      missed = (await read()) ? 0 : missed + 1;
      if (missed < GIVE_UP) continue;
      holds({ job: null }); // the server is gone, and what it did with it
      set({ queue: [] });
      break;
    }
    const [change] = state.queue;
    try {
      const job = await api.begin(change);
      holds({ job });
    } catch (/** @type {any} */ err) {
      if (err?.code === 'extension_busy') {
        await sleep(POLL_MS); // another tab's: after it
        await read();
        continue;
      }
      fail({ ...change, code: null, message: message(err) });
      onSettled(change, true);
    }
    set({ queue: state.queue.filter((c) => c !== change) });
  }
  working = false;
}

/**
 * Turn an extension on or off, remove it or put it back: each is done when
 * the server answers, with the row as it now is.
 * @param {Promise<import('./model.js').ExtensionRow>} asked
 */
export async function mark(asked) {
  const row = await asked;
  holds({ extensions: state.listing?.extensions.map((r) => (r.id === row.id ? row : r)) ?? [] });
}

/** Restart the server, then load the page again: an extension's page script loads when the page does. */
export async function restart() {
  const before = state.listing?.boot;
  set({ restart: 'going' });
  try {
    await api.restart();
  } catch (err) {
    set({ restart: '' });
    throw err;
  }
  const until = Date.now() + RESTART_WAIT_MS;
  while (Date.now() < until) {
    await sleep(RESTART_POLL_MS);
    const now = await api.list().catch(() => null);
    if (!now || now.boot === before) continue; // the old process still answers
    sessionStorage.setItem(RESTARTED_KEY, '1');
    location.reload();
    return;
  }
  set({ restart: 'failed' });
}

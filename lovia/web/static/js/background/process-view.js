// One background command in the panel's viewer: what it was, how it stands,
// and its log — fetched by pages, followed while more may come. The viewer is
// files.js's; this is a guest in it (see `openGuest`): its header block and
// its body are Preact roots of their own, drawn from the state kept here.
// What they say is background-pages.js's.
import { render } from '../../vendor/preact.js';
import { useState } from '../../vendor/preact-hooks.js';
import { t } from '../core/i18n.js';
import { store } from '../core/store.js';
import { api } from '../core/api.js';
import { glyph } from '../ui/glyph.js';
import { html } from '../ui/preact-html.js';
import { toast } from '../ui/toast.js';
import { copyToClipboard } from '../ui/copy.js';
import { formatDateTime } from '../core/util.js';
import { Elapsed } from './background-view.js';
import { PAGE_CHARS, POLL_MAX_MS, POLL_MS, processInfo, readPage } from './background-pages.js';
import { createLogBlocks } from './log-blocks.js';
import { Log } from './log-view.js';

/**
 * The header block: the command, then where, when and how it stands.
 * @param {{ p: any, onStop: () => Promise<void> }} props
 */
function Info({ p, onStop }) {
  // The stop waits for its answer.
  const [busy, setBusy] = useState(false);
  const stop = async () => {
    setBusy(true);
    await onStop();
    setBusy(false);
  };
  const copy = async () => {
    if (await copyToClipboard(p.command)) toast(t('toast.contentCopied'));
  };
  const i = processInfo(p);
  return html`
    <div class="lv-proc-info-cmd">
      <code>${p.command}</code>
      <button
        type="button"
        class="lv-btn-icon"
        title=${t('bg.copyCommand')}
        aria-label=${t('bg.copyCommand')}
        onClick=${copy}
      >
        ${glyph('copy', 13)}
      </button>
    </div>
    <div class="lv-proc-info-meta">
      ${i.cwd !== null &&
      html`
        <span class="lv-proc-info-cwd" title=${i.cwd}>${i.cwd}</span>
      `}
      ${i.startedAt !== null && html`<span>${formatDateTime(i.startedAt, { seconds: true })}</span>`}
      <span class=${i.danger ? 'lv-danger' : undefined}>
        ${i.how}
        ${i.running && [' ', html`<${Elapsed} since=${i.startedAt} />`]}
      </span>
      ${i.running &&
      html`
        <button
          type="button"
          class="lv-btn lv-btn-ghost lv-btn-sm"
          disabled=${busy}
          onClick=${stop}
        >
          ${glyph('square', 12)}
          ${t('bg.stop')}
        </button>
      `}
    </div>
  `;
}

/**
 * What the page says instead of a log (no output, gone, failed), and the log.
 * @param {{ note: { text: string, hidden: boolean }, log: import('./log-blocks.js').LogShown,
 *   place: number | null }} props
 */
function Body({ note, log, place }) {
  return html`
    <div class="lv-proc-note" hidden=${note.hidden}>${note.text}</div>
    <${Log} log=${log} place=${place} />
  `;
}

/**
 * @param {string} sessionId
 * @param {any} proc A row of GET …/processes.
 * @param {{ stop: (processId: string) => Promise<void> }} actions
 * @returns {import('../files/files.js').ViewerGuest & { update: (proc: any) => void }}
 */
export function processGuest(sessionId, proc, { stop }) {
  let p = proc;
  const log = createLogBlocks();
  let note = { text: '', hidden: true };
  let place = /** @type {number | null} */ (null); // see log-view.js's Log
  let places = 0;

  const info = document.createElement('div');
  info.className = 'lv-proc-info';
  const content = document.createElement('div');
  const onStop = () => stop(p.process_id);
  function draw() {
    render(html`<${Info} p=${p} onStop=${onStop} />`, info);
    render(html`<${Body} note=${note} log=${log.shown()} place=${place} />`, content);
  }
  draw();

  // ---- the log: one fetch at a time, the next one timed by the last
  let next = 0;
  let timer = null;
  let delay = POLL_MS;
  let over = false; // read to its end, or gone
  let mounted = false;
  let busy = false;

  function schedule(ms) {
    clearTimeout(timer);
    timer = null;
    if (mounted && !over && !document.hidden) timer = setTimeout(fetchPage, ms);
  }

  /** On screen: not behind a closed panel (a phone's is there, but not
   * visible) or a full-page view. */
  const shown = () =>
    content.getClientRects().length > 0 && getComputedStyle(content).visibility === 'visible';

  async function fetchPage() {
    if (busy) return;
    if (!shown()) return schedule(POLL_MAX_MS);
    busy = true;
    try {
      const page = await api.processOutput(sessionId, p.process_id, {
        after: next,
        limit: PAGE_CHARS,
      });
      // A late page of a log no longer on screen draws nothing.
      if (!mounted) return;
      note = { ...note, hidden: true };
      const read = readPage(next, delay, page);
      if (read.gap > 0) log.gap(read.gap);
      if (page.text) log.append(page.text);
      next = read.next;
      over = read.over;
      if (read.noOutput) note = { text: t('bg.noOutput'), hidden: false };
      delay = read.delay;
      draw();
      schedule(read.wait);
    } catch (err) {
      if (!mounted) return;
      if (err?.status === 404) {
        over = true;
        say(t('bg.logGone'));
      } else {
        say(err?.message || t('bg.logFailed'));
        schedule(POLL_MAX_MS);
      }
    } finally {
      busy = false;
    }
  }

  function say(message) {
    note = { text: message, hidden: false };
    draw();
  }

  /** The log is put somewhere (null: taken away), and follows its scroll. */
  function placed(on) {
    place = on ? ++places : null;
    draw();
  }

  const onVisible = () => {
    if (!busy && shown()) schedule(0);
  };
  let offPanel = null;

  return {
    key: `cmd:${p.process_id}`,
    name: p.title || p.command.split('\n')[0],
    title: p.title ? `${p.title}\n${p.command}` : p.command,
    copy: { label: t('bg.copyCommand'), text: p.command },
    download: api.processLogUrl(sessionId, p.process_id),
    info,
    content,
    text: () => log.text(),
    mount() {
      mounted = true;
      placed(true);
      document.addEventListener('visibilitychange', onVisible);
      offPanel = store.on('panel-changed', onVisible);
      schedule(0);
    },
    moved: () => placed(true),
    leaving: () => placed(false),
    unmount() {
      mounted = false;
      clearTimeout(timer);
      timer = null;
      placed(false);
      document.removeEventListener('visibilitychange', onVisible);
      offPanel?.();
    },
    /** The command as just listed: its state, and maybe more output. */
    update(row) {
      const ended = p.status === 'running' && row.status !== 'running';
      p = row;
      draw();
      if (ended && mounted && !over && !busy) schedule(0);
    },
  };
}

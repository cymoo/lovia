// One subagent task in the panel's viewer: what it was asked, what it is
// doing, what it reported — not its transcript, which is a chat of its own,
// one button away. The viewer is files.js's; this is a guest in it (see
// `openGuest`): its header block and its body are Preact roots of their own,
// drawn from the state kept here. What they say is background-pages.js's.
import { render } from '../../vendor/preact.js';
import { useLayoutEffect, useRef } from '../../vendor/preact-hooks.js';
import { t } from '../core/i18n.js';
import { store } from '../core/store.js';
import { api } from '../core/api.js';
import { glyph } from '../ui/glyph.js';
import { html } from '../ui/preact-html.js';
import { addCodeBlockControls } from '../ui/copy.js';
import { highlightIn, renderMarkdownInto } from '../core/util.js';
import { Elapsed, useConfirm } from './background-view.js';
import { summaryWanted, taskBody, taskInfo } from './background-pages.js';

// While the task is at work and on screen: its step is told by no event.
const POLL_MS = 3000;

/**
 * The header block: how it stands, its stop (which asks once more: the task
 * ends where it is, and reports nothing) and the way to its chat.
 * @param {{ item: import('./background-items.js').BackgroundItem,
 *   onStop: () => void, onOpen: () => void }} props
 */
function Info({ item, onStop, onOpen }) {
  const [armed, arm, onConfirmKey] = useConfirm();
  const stop = () => {
    if (!armed) return arm(true);
    arm(null);
    onStop();
  };
  const i = taskInfo(item);
  return html`
    <div class="lv-proc-info-meta">
      <span class=${i.danger ? 'lv-danger' : undefined}>
        ${i.status}
        ${i.clock !== null && [' ', html`<${Elapsed} since=${i.clock} />`]}
      </span>
      <span class="lv-proc-info-actions">
        ${i.stop &&
        html`
          <button
            type="button"
            class=${armed ? 'lv-btn lv-btn-ghost lv-btn-sm lv-btn-danger' : 'lv-btn lv-btn-ghost lv-btn-sm'}
            onClick=${stop}
            onKeyDown=${onConfirmKey}
          >
            ${armed ? t('bg.confirmStop') : [glyph('square', 12), t('bg.stop')]}
          </button>
        `}
        <button
          type="button"
          class="lv-btn lv-btn-ghost lv-btn-sm"
          onClick=${onOpen}
        >
          ${glyph('external-link', 12)}
          ${t('bg.openChat')}
        </button>
      </span>
    </div>
  `;
}

/**
 * Its report, or how it failed. The report is Markdown, drawn as a reply is,
 * into an element Preact leaves alone; drawn again only when it changes,
 * which keeps the selection and the scroll.
 * @param {{ answer: NonNullable<import('./background-pages.js').TaskBody['answer']> }} props
 */
function Answer({ answer }) {
  const body = useRef(/** @type {HTMLElement | null} */ (null));
  useLayoutEffect(() => {
    const el = /** @type {HTMLElement} */ (body.current);
    if (answer.error) {
      el.textContent = answer.text;
      return;
    }
    // A relative image or link is a file of the task's agent's workspace.
    renderMarkdownInto(el, answer.text, { agent: answer.agent || undefined });
    highlightIn(el);
    addCodeBlockControls(el);
  }, [answer.text]);
  // The transcript's typography, as a Markdown file in the viewer.
  return html`
    <div class="lv-files-group-label lv-task-answer-head">${answer.head}</div>
    <div class="lv-turn">
      <div class="lv-body" ref=${body}></div>
    </div>
  `;
}

/**
 * @param {{ note: { text: string, hidden: boolean },
 *   body: import('./background-pages.js').TaskBody }} props
 */
function Body({ note, body }) {
  // Whether the prompt is open is the <details>' own.
  return html`
    <div class="lv-proc-note" hidden=${note.hidden}>${note.text}</div>
    <details class="lv-task-prompt">
      <summary>${t('bg.prompt')}</summary>
      <div class="lv-task-prompt-body">${body.prompt}</div>
    </details>
    <div class="lv-task-step" hidden=${body.stepHidden}>${body.step}</div>
    <div>
      ${body.answer && html`<${Answer} answer=${body.answer} />`}
    </div>
  `;
}

/**
 * @param {import('./background-items.js').BackgroundItem} first
 * @param {{ stop: (id: string) => Promise<void>, open: (id: string) => void }} actions
 * @returns {import('../files/files.js').ViewerGuest & { update: (item: any) => void }}
 */
export function taskGuest(first, { stop, open }) {
  let item = first;
  let summary = /** @type {any} */ (null);
  // Whether the last summary that came was of the task at work: an ended
  // task is asked until one of it as ended has come.
  let fetchedLive = /** @type {boolean | null} */ (null);
  let note = { text: '', hidden: true };
  // The body as last drawn: when its summary comes while it is shown, and
  // when the list tells of the task without a change of state.
  let body = taskBody(item, null);
  let mounts = 0; // each time on screen, its stop starts unasked

  const info = document.createElement('div');
  info.className = 'lv-proc-info';
  const content = document.createElement('div');
  content.className = 'lv-task-detail';
  const onStop = () => void stop(item.id);
  const onOpen = () => open(item.id);
  function draw() {
    render(html`<${Info} key=${mounts} item=${item} onStop=${onStop} onOpen=${onOpen} />`, info);
    render(html`<${Body} note=${note} body=${body} />`, content);
  }
  draw();

  // ---- loading
  let mounted = false;
  let timer = null;
  let busy = false;
  let again = false;
  let offPanel = null;
  const shown = () =>
    content.getClientRects().length > 0 && getComputedStyle(content).visibility === 'visible';

  async function load() {
    clearTimeout(timer);
    if (busy) {
      again = true;
      return;
    }
    busy = true;
    let gone = false;
    try {
      const asked = item.live;
      summary = await api.sessionSummary(item.id);
      fetchedLive = asked;
      note = { ...note, hidden: true };
      // A late summary of a page no longer shown is not drawn.
      if (mounted) body = taskBody(item, summary);
    } catch (err) {
      gone = err?.status === 404;
      note = { text: gone ? t('bg.taskGone') : err?.message || t('bg.logFailed'), hidden: false };
    } finally {
      busy = false;
    }
    draw();
    if (!mounted || gone) return;
    if (again) {
      again = false;
      return void load();
    }
    poll();
  }
  function poll() {
    clearTimeout(timer);
    if (!mounted || !summaryWanted(item, fetchedLive)) return;
    timer = setTimeout(() => {
      if (document.hidden || !shown()) poll();
      else void load();
    }, POLL_MS);
  }
  const onVisible = () => {
    if (!document.hidden && shown()) void load();
  };

  return {
    key: item.key,
    name: item.title,
    title: item.title,
    get copy() {
      return { label: t('bg.copyPrompt'), text: summary?.prompt ?? item.title };
    },
    download: null,
    wrap: false,
    info,
    content,
    text: () => summary?.report || summary?.error?.message || summary?.prompt || item.title,
    mount() {
      mounted = true;
      mounts++;
      draw();
      document.addEventListener('visibilitychange', onVisible);
      offPanel = store.on('panel-changed', onVisible);
      void load();
    },
    moved() {},
    leaving() {},
    unmount() {
      mounted = false;
      clearTimeout(timer);
      document.removeEventListener('visibilitychange', onVisible);
      offPanel?.();
    },
    /** The task as the list has it now. */
    update(next) {
      const moved = next.state !== item.state || next.live !== item.live;
      item = next;
      if (!(moved && mounted)) body = taskBody(item, summary);
      draw();
      if (moved && mounted) void load();
    },
  };
}

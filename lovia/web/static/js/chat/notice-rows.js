// The inline rows the transcript says a run's trouble with: an error notice,
// the "send a message to continue" row, a reply cut at the output limit, the
// MCP servers a run started without, a refused message's reason, a call that
// waits, the Reconnect row.
// Builders only: chat.js puts each where it goes (most at the cursor) and
// imports nothing from here but these; this imports nothing of chat.js.
import { t } from '../core/i18n.js';
import { store } from '../core/store.js';
import { cloneTemplate } from '../core/util.js';
import { openSettings } from '../settings/settings.js';
import { icon } from '../ui/icons.js';
import { viewOnly } from './read-only.js';
import { humanizeError, settingsPageFor } from './run-errors.js';

// A run-level error that the run itself recovers from — most commonly a tool
// raising, which lovia feeds back to the model to handle. Show it as a quiet
// inline notice (no Retry: re-sending the whole turn doesn't retry the tool,
// and the model usually copes on its own).
/**
 * @param {string} message
 * @param {string} [code]
 * @returns {HTMLElement}
 */
export function errorNotice(message, code) {
  const note = document.createElement('div');
  note.className = 'lv-error-notice';
  note.innerHTML = icon('triangle-alert', { size: 15, cls: 'lv-error-notice-icon' });
  const main = document.createElement('div');
  main.className = 'lv-error-notice-main';
  const hint = humanizeError(message, code);
  const head = document.createElement('div');
  head.textContent = hint ?? String(message);
  main.appendChild(head);
  if (hint) {
    // The raw error, one click away: friendly never means destroyed.
    const detail = document.createElement('details');
    detail.className = 'lv-error-notice-detail';
    const summary = document.createElement('summary');
    summary.textContent = t('chat.errorDetails');
    const raw = document.createElement('div');
    raw.textContent = String(message);
    detail.append(summary, raw);
    main.appendChild(detail);
  }
  note.appendChild(main);
  return note;
}

/**
 * Under a run that ended on an error: the chat's next message continues it
 * (the server resumes an interrupted run with it), plus the settings that
 * may fix the cause. No Retry: re-sending a message would start the work
 * over, and the page may hold another chat's last message.
 * @param {string} code The code of the run's last error (run-errors.js).
 * @returns {HTMLElement} The row; empty when it has nothing to offer.
 */
export function continueRow(code) {
  const node = document.createElement('div');
  node.className = 'lv-retry-row';
  // A task's chat takes no message: the notice above is all there is to say.
  if (!viewOnly()) {
    const hint = document.createElement('span');
    hint.className = 'lv-continue-hint';
    hint.textContent = t('chat.sendToContinue');
    node.appendChild(hint);
  }
  const fix = settingsPageFor(code);
  if (fix === 'models' && store.hasModels) {
    node.appendChild(settingsButton('models', t('chat.openModelSettings')));
  }
  if (fix === 'assistant' && store.canConfigure) {
    node.appendChild(settingsButton('assistant', t('chat.changeTurnLimit')));
  }
  return node;
}

/**
 * A notice's way to the settings page that fixes it.
 * @param {'models' | 'assistant' | 'mcp'} page
 * @param {string} label
 * @returns {HTMLButtonElement}
 */
function settingsButton(page, label) {
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'lv-btn lv-btn-ghost lv-btn-sm';
  btn.textContent = label;
  btn.addEventListener('click', () => openSettings(page));
  return btn;
}

/**
 * Under a reply cut at the model's output limit: why it stops short, or says
 * nothing at all.
 * @returns {HTMLElement}
 */
export function cutNotice() {
  const note = document.createElement('div');
  note.className = 'lv-cut-notice';
  note.setAttribute('role', 'status');
  note.innerHTML = icon('triangle-alert', { size: 15, cls: 'lv-cut-notice-icon' });
  const main = document.createElement('div');
  main.className = 'lv-cut-notice-main';
  const head = document.createElement('div');
  head.textContent = t(store.hasModels ? 'chat.replyCutRaise' : 'chat.replyCut');
  main.appendChild(head);
  if (store.hasModels) {
    const open = settingsButton('models', t('chat.openModelSettings'));
    open.classList.add('lv-cut-notice-open');
    main.appendChild(open);
  }
  note.appendChild(main);
  return note;
}

// Settings → MCP servers this run started without (it goes on, minus their
// tools): which ones, why on demand, and the way to the page that fixes it.
// Each failure arrives as it happens; one run's gather in one note.
/** @type {WeakMap<HTMLElement, { name: string, error: string }[]>} */
const _mcpNoted = new WeakMap();

/**
 * The note for the MCP servers a run started without: `existing`, the reply's
 * note so far, redrawn with `added` too, else a new one.
 * @param {HTMLElement | null} existing
 * @param {{ name: string, error: string }[]} added
 * @returns {HTMLElement}
 */
export function mcpNotice(existing, added) {
  const servers = [...(existing ? _mcpNoted.get(existing) || [] : []), ...added];
  const note = existing || document.createElement('div');
  _mcpNoted.set(note, servers);
  note.className = 'lv-mcp-notice';
  note.setAttribute('role', 'status');
  note.innerHTML = icon('triangle-alert', { size: 15, cls: 'lv-mcp-notice-icon' });
  const main = document.createElement('div');
  main.className = 'lv-mcp-notice-main';
  const head = document.createElement('div');
  head.textContent = t('chat.mcpUnavailable', { names: servers.map((s) => s.name).join(', ') });
  const detail = document.createElement('details');
  detail.className = 'lv-error-notice-detail';
  const summary = document.createElement('summary');
  summary.textContent = t('chat.errorDetails');
  const why = document.createElement('div');
  why.textContent = servers.map((s) => `${s.name}: ${s.error}`).join('\n');
  detail.append(summary, why);
  main.append(head, detail);
  if (store.canConfigure) {
    const open = settingsButton('mcp', t('chat.mcpSettings'));
    open.classList.add('lv-mcp-notice-open');
    main.appendChild(open);
  }
  note.appendChild(main);
  return note;
}

/**
 * Why an input guardrail refused a queued message, under its muted bubble.
 * @param {string} reason
 * @returns {HTMLElement}
 */
export function rejectedNote(reason) {
  const note = document.createElement('div');
  note.className = 'lv-rejected-note';
  note.textContent = `${t('chat.inputRejected')} ${reason}`;
  return note;
}

/**
 * What a suspended run waits on when no card answers it: tool `name`'s call.
 * @param {string} name
 * @returns {HTMLElement}
 */
export function toolWaitingNote(name) {
  const note = document.createElement('div');
  note.className = 'lv-run-waiting';
  note.textContent = t('run.toolWaiting', { name });
  return note;
}

// The give-up affordance: a manual "Reconnect" at the transcript tail.
/**
 * @param {() => void} reconnect Its click, once the row is gone.
 * @returns {HTMLElement}
 */
export function reconnectRow(reconnect) {
  const node = cloneTemplate('tmpl-retry');
  node.id = 'reconnect-row';
  const btn = node.querySelector('.lv-retry-btn');
  btn.textContent = t('chat.reconnect');
  btn.addEventListener('click', () => {
    node.remove();
    reconnect();
  });
  return node;
}

// The card for what an MCP server asks the user in the middle of a tool call
// (the `elicitation` frame): a form to fill in, a yes-or-no, or a link to
// open. Answered over POST /api/chat/elicit; closed by `elicitation_resolved`,
// from whichever tab answered, or by the run's end. Where a card goes is
// chat.js's, handed in through initElicitationCards; this imports nothing of
// chat.js.
import { api } from '../core/api.js';
import { t } from '../core/i18n.js';
import { store } from '../core/store.js';
import { cloneTemplate } from '../core/util.js';
import { toast } from '../ui/toast.js';
import { announce, promptEl } from './chat-dom.js';
import { invalidateView } from './chat-view-state.js';
import { fieldValue, schemaFields, toLocalInput } from './elicitation-fields.js';

/**
 * @typedef {import('./elicitation-fields.js').Field} Field
 * @typedef {object} Elicitation The `elicitation` frame.
 * @property {string} id
 * @property {string | null} server
 * @property {string} message
 * @property {object | null} schema
 * @property {string | null} url
 * @property {number | null} timeout
 * @property {number | null} expires_at
 * @typedef {object} Resolved The `elicitation_resolved` frame.
 * @property {string} id
 * @property {'accept' | 'decline' | 'cancel'} action
 * @property {'user' | 'timeout' | 'cancel'} [cause]
 */

/** Puts a new card at the run's cursor; false when there is no reply to hold it. */
let place = /** @type {(node: HTMLElement) => boolean} */ (() => false);

/** @param {{ place: (node: HTMLElement) => boolean }} deps */
export function initElicitationCards(deps) {
  place = deps.place;
}

/**
 * What a card knows besides what it shows.
 * @type {WeakMap<HTMLElement, { data: Elicitation, kind: 'form' | 'confirm' | 'link' | 'unsupported', timer?: number, echo?: string }>}
 */
const cards = new WeakMap();

function findCard(id) {
  const escaped = window.CSS?.escape ? CSS.escape(id) : id.replace(/["\\]/g, '\\$&');
  return /** @type {HTMLElement | null} */ (
    document.querySelector(`#transcript .lv-elicit[data-elicit-id="${escaped}"]`)
  );
}

/** The head: who asks, in the server's own name, then `title`. */
function setHead(node, title) {
  const head = node.querySelector('.lv-elicit-title');
  const server = document.createElement('span');
  server.className = 'lv-elicit-server';
  server.textContent = cards.get(node)?.data.server || t('elicit.aServer');
  head.replaceChildren(server, title);
}

/** The link's host, or null when it is none a page may open. */
function linkHost(url) {
  try {
    const parsed = new URL(url);
    return parsed.protocol === 'http:' || parsed.protocol === 'https:' ? parsed.host : null;
  } catch {
    return null;
  }
}

/**
 * @param {HTMLElement} node
 * @param {Field} field
 * @param {number} n The field's place: its controls' ids and names.
 */
function fieldRow(node, field, n) {
  const id = `lv-elicit-${node.dataset.elicitId}-${n}`;
  const grouped = field.kind === 'choice' || field.kind === 'choices';
  const row = document.createElement(grouped ? 'fieldset' : 'div');
  row.className = 'lv-elicit-field';
  row.dataset.field = field.name;

  const label = document.createElement(grouped ? 'legend' : 'label');
  label.className = 'lv-elicit-label';
  label.textContent = field.label;
  if (field.required && field.kind !== 'boolean') {
    const star = document.createElement('span');
    star.className = 'lv-elicit-required';
    star.title = t('elicit.required');
    star.textContent = '*';
    label.append(star);
  }
  const desc = document.createElement('div');
  desc.className = 'lv-elicit-desc';
  desc.textContent = field.description;

  if (field.kind === 'boolean') {
    const tick = document.createElement('label');
    tick.className = 'lv-elicit-choice';
    const box = document.createElement('input');
    box.type = 'checkbox';
    box.checked = field.value === true;
    const name = document.createElement('span');
    name.className = 'lv-elicit-label';
    name.textContent = field.label;
    tick.append(box, name);
    row.append(tick);
    if (field.description) row.append(desc);
    return row;
  }
  row.append(label);
  if (field.description) row.append(desc);

  if (grouped) {
    const box = document.createElement('div');
    box.className = 'lv-elicit-choices';
    const picked = new Set(Array.isArray(field.value) ? field.value : [field.value]);
    for (const option of field.options) {
      const choice = document.createElement('label');
      choice.className = 'lv-elicit-choice';
      const input = document.createElement('input');
      input.type = field.kind === 'choices' ? 'checkbox' : 'radio';
      input.name = id;
      input.value = option.value;
      input.checked = picked.has(option.value);
      // One of a required group must be picked: the browser checks radios.
      if (field.kind === 'choice') input.required = field.required;
      choice.append(input, option.label);
      box.append(choice);
    }
    row.append(box);
    return row;
  }

  const input = document.createElement('input');
  input.className = 'lv-elicit-input';
  input.id = id;
  /** @type {HTMLLabelElement} */ (label).htmlFor = id;
  input.required = field.required;
  if (field.kind === 'number') {
    input.type = 'number';
    input.step = field.integer ? '1' : 'any';
    if (field.min !== undefined) input.min = String(field.min);
    if (field.max !== undefined) input.max = String(field.max);
    if (field.value !== undefined) input.value = String(field.value);
  } else {
    input.type = field.inputType;
    if (field.min !== undefined) input.minLength = field.min;
    if (field.max !== undefined) input.maxLength = field.max;
    if (typeof field.value === 'string') {
      input.value = input.type === 'datetime-local' ? toLocalInput(field.value) : field.value;
    }
  }
  row.append(input);
  return row;
}

/** What `field`'s controls hold, as fieldValue reads it. */
function rawValue(row, field) {
  if (field.kind === 'boolean') return row.querySelector('input').checked;
  if (field.kind === 'text' || field.kind === 'number') return row.querySelector('input').value;
  const picked = [...row.querySelectorAll('input:checked')].map((i) => i.value);
  return field.kind === 'choices' ? picked : (picked[0] ?? '');
}

/**
 * How many of a several-choice field must and may be picked, which the
 * browser does not check: say so on its first box. True when all are right.
 * @param {HTMLFormElement} form
 * @param {Field[]} fields
 */
function checkPicks(form, fields) {
  let ok = true;
  for (const field of fields) {
    if (field.kind !== 'choices') continue;
    const row = form.querySelector(`[data-field="${CSS.escape(field.name)}"]`);
    const boxes = /** @type {HTMLInputElement[]} */ ([...row.querySelectorAll('input')]);
    const picked = boxes.filter((b) => b.checked).length;
    const least = Math.max(field.min ?? 0, field.required ? 1 : 0);
    let wrong = '';
    if (picked < least) wrong = t('elicit.pickAtLeast', { n: least });
    else if (field.max !== undefined && picked > field.max) {
      wrong = t('elicit.pickAtMost', { n: field.max });
    }
    boxes[0]?.setCustomValidity(wrong);
    if (wrong) ok = false;
  }
  return ok;
}

/** The values as the card shows them once sent: a line a field. */
function echoOf(fields, values) {
  const lines = [];
  for (const field of fields) {
    const value = values[field.name];
    if (value === undefined) continue;
    const label = (v) => field.options?.find((o) => o.value === v)?.label ?? String(v);
    let shown;
    if (typeof value === 'boolean') shown = t(value ? 'elicit.yes' : 'elicit.no');
    else if (Array.isArray(value)) shown = value.map(label).join(t('elicit.listSeparator'));
    else shown = field.kind === 'choice' ? label(value) : String(value);
    lines.push(t('elicit.pair', { label: field.label, value: shown }));
  }
  return lines.join('\n');
}

/**
 * Send the card's answer. True when the server took it.
 * @param {HTMLElement} node
 * @param {'accept' | 'decline'} action
 * @param {Record<string, unknown>} [content]
 */
async function send(node, action, content) {
  const card = cards.get(node);
  if (!card || node.classList.contains('lv-resolved') || node.dataset.sending) return false;
  node.dataset.sending = '1';
  const buttons = /** @type {NodeListOf<HTMLButtonElement>} */ (
    node.querySelectorAll('.lv-elicit-actions .lv-btn')
  );
  for (const b of buttons) b.disabled = true;
  try {
    const body = { session_id: store.sessionId, id: card.data.id, action };
    const res = await api.elicit(content === undefined ? body : { ...body, content });
    if (res.ok) return true;
    if (res.status === 404) {
      // Nothing waits any more (answered in another tab, timed out, the run
      // stopped): its own frame says which, unless it never reaches here.
      resolveElicitation({ id: card.data.id, action: 'cancel' });
      return false;
    }
    throw new Error(String(res.status));
  } catch (err) {
    // The request still waits server-side: keep the card for another try.
    console.error(err);
    toast(t('elicit.sendFailed'), { type: 'error' });
    return false;
  } finally {
    delete node.dataset.sending;
    for (const b of buttons) b.disabled = false;
  }
}

/** The last minute of a request that expires says so on its card. */
function watchExpiry(node, expiresAt) {
  const card = cards.get(node);
  if (!card || expiresAt == null) return;
  const soon = () => {
    if (node.classList.contains('lv-resolved') || node.dataset.opened) return;
    const note = node.querySelector('.lv-elicit-note');
    note.textContent = t('elicit.soon');
    note.classList.add('lv-soon');
  };
  const wait = expiresAt * 1000 - 60_000 - Date.now();
  if (wait <= 0) soon();
  else card.timer = window.setTimeout(soon, wait);
}

/**
 * Build the card for one request.
 * @param {Elicitation} data
 */
export function buildElicitationCard(data) {
  const node = /** @type {HTMLFormElement} */ (cloneTemplate('tmpl-elicitation'));
  node.dataset.elicitId = data.id;
  const host = data.url ? linkHost(data.url) : null;
  const fields = data.url ? null : schemaFields(data.schema);
  /** @type {'form' | 'confirm' | 'link' | 'unsupported'} */
  const kind = host ? 'link' : !fields ? 'unsupported' : fields.length ? 'form' : 'confirm';
  cards.set(node, { data, kind });

  const text = node.querySelector('.lv-question-text');
  text.textContent = data.message;
  const decline = /** @type {HTMLButtonElement} */ (node.querySelector('.lv-elicit-decline'));
  const submit = /** @type {HTMLButtonElement} */ (node.querySelector('.lv-elicit-submit'));
  decline.textContent = t('elicit.decline');
  decline.addEventListener('click', async () => {
    if (await send(node, 'decline')) resolveElicitation({ id: data.id, action: 'decline' });
  });
  // Enter in a field submits, as in any form; the card's own handlers answer.
  node.addEventListener('submit', (e) => e.preventDefault());

  if (kind === 'unsupported') {
    console.warn('lovia: an MCP form this page cannot draw', data.server, data.schema);
    setHead(node, t('elicit.unsupportedHead'));
    text.textContent = t('elicit.unsupported');
    node.querySelector('.lv-elicit-fields').remove();
    submit.remove();
  } else if (kind === 'link') {
    buildLink(node, data, host);
  } else {
    setHead(node, t(kind === 'form' ? 'elicit.formHead' : 'elicit.confirmHead'));
    submit.textContent = t(kind === 'form' ? 'elicit.submit' : 'elicit.confirm');
    const box = node.querySelector('.lv-elicit-fields');
    fields.forEach((field, i) => box.append(fieldRow(node, field, i)));
    if (kind === 'confirm') box.remove();
    // Before the browser's own check, which the click starts: a group with
    // too few picked is reported with the rest.
    submit.addEventListener('click', () => checkPicks(node, fields));
    node.addEventListener('change', () => checkPicks(node, fields));
    node.addEventListener('submit', async () => {
      const values = {};
      for (const field of fields) {
        const row = node.querySelector(`[data-field="${CSS.escape(field.name)}"]`);
        const value = fieldValue(field, rawValue(row, field));
        if (value !== undefined) values[field.name] = value;
      }
      if (!(await send(node, 'accept', values))) return;
      // Shown only here, where it was typed: the answer is in no frame.
      cards.get(node).echo = echoOf(fields, values);
      resolveElicitation({ id: data.id, action: 'accept' });
    });
  }
  watchExpiry(node, data.expires_at);
  return node;
}

function buildLink(node, data, host) {
  setHead(node, t('elicit.linkHead'));
  node.querySelector('.lv-elicit-fields').remove();
  // The whole address, its host standing out: where the link really goes.
  const shown = node.querySelector('.lv-elicit-url');
  const at = data.url.indexOf(host);
  const strong = document.createElement('b');
  strong.textContent = host;
  shown.replaceChildren(data.url.slice(0, at), strong, data.url.slice(at + host.length));
  shown.hidden = false;
  if (host.split('.').some((label) => label.startsWith('xn--'))) {
    const warn = node.querySelector('.lv-elicit-warn');
    warn.textContent = t('elicit.punycode');
    warn.hidden = false;
  }
  const open = () => window.open(data.url, '_blank', 'noopener,noreferrer');
  const submit = /** @type {HTMLButtonElement} */ (node.querySelector('.lv-elicit-submit'));
  submit.type = 'button';
  submit.textContent = t('elicit.open', { host });
  submit.addEventListener('click', async () => {
    // Opened in the click itself, or the browser takes it for a pop-up.
    open();
    if (!(await send(node, 'accept'))) return;
    // The server now waits for what the user does there: the card stays,
    // with the link, until its call ends (elicitationCallEnded).
    node.dataset.opened = '1';
    setHead(node, t('elicit.linkWaiting'));
    const again = document.createElement('button');
    again.type = 'button';
    again.className = 'lv-elicit-again';
    again.textContent = t('elicit.openAgain');
    again.addEventListener('click', open);
    const note = node.querySelector('.lv-elicit-note');
    note.classList.remove('lv-soon');
    note.replaceChildren(t('elicit.openedNote'), again);
    for (const b of node.querySelectorAll('.lv-elicit-actions .lv-btn')) b.remove();
  });
}

/**
 * A server asked: draw its card at the run's cursor, once however often the
 * frame comes (a reconnect replays it).
 * @param {Elicitation} data
 */
export function showElicitation(data) {
  if (!data?.id || findCard(data.id)) return;
  const node = buildElicitationCard(data);
  if (!place(node)) return;
  const server = data.server || t('elicit.aServer');
  announce(t('a11y.elicitationAsked', { server }), { assertive: true });
  focusCard(node);
}

// The neutral-ground rule of the approval and question cards: the keyboard
// goes to the card only when nothing else holds it. Never to a link's button:
// an Enter meant for the composer must not open a page.
function focusCard(node) {
  if (cards.get(node)?.kind === 'link' || document.querySelector('dialog[open]')) return;
  const ae = document.activeElement;
  const neutral = !ae || ae === document.body || (ae === promptEl && !promptEl.value.trim());
  if (!neutral) return;
  const target = node.querySelector(
    '.lv-elicit-input, .lv-elicit-choice input, .lv-elicit-submit, .lv-elicit-decline',
  );
  /** @type {HTMLElement | null} */ (target)?.focus({ preventScroll: true });
}

/** Fold the card into the one line that says how it ended. */
function collapse(node, status, line = '') {
  const card = cards.get(node);
  window.clearTimeout(card?.timer);
  // As an answered question: a redraw asks the server, none uses older state.
  invalidateView();
  node.classList.add('lv-resolved');
  delete node.dataset.opened;
  setHead(node, ` · ${status}`);
  for (const part of node.querySelectorAll(
    '.lv-question-text, .lv-elicit-url, .lv-elicit-warn, .lv-elicit-fields, .lv-elicit-actions',
  )) {
    part.remove();
  }
  if (line) {
    const echo = document.createElement('div');
    echo.className = 'lv-question-answer';
    echo.textContent = line;
    node.append(echo);
  }
}

/** Why nobody's answer counted, in a line; none when the page was not told. */
function lostLine(data, cause) {
  if (cause === 'cancel') return t('elicit.stopped');
  if (cause !== 'timeout') return '';
  const minutes = (data.timeout ?? 0) / 60;
  return Number.isInteger(minutes) && minutes >= 1
    ? t('elicit.timedOut', { minutes })
    : t('elicit.timedOutSoon');
}

/**
 * The request was settled, here or in another tab.
 * @param {Resolved} resolved
 */
export function resolveElicitation({ id, action, cause }) {
  const node = findCard(id);
  const card = node && cards.get(node);
  if (!card || node.classList.contains('lv-resolved')) return;
  if (action === 'decline') return collapse(node, t('elicit.declined'));
  if (action === 'cancel') return collapse(node, t('elicit.expired'), lostLine(card.data, cause));
  // A link opened in this tab stays until its call ends.
  if (node.dataset.opened) return;
  if (card.kind === 'link') return collapse(node, t('elicit.opened'));
  collapse(node, t(card.kind === 'confirm' ? 'elicit.confirmed' : 'elicit.submitted'), card.echo);
}

function openCards() {
  return /** @type {NodeListOf<HTMLElement>} */ (
    document.querySelectorAll('#transcript .lv-elicit:not(.lv-resolved)')
  );
}

/** A tool call ended: a link opened for it has done its part. */
export function elicitationCallEnded() {
  for (const node of openCards()) {
    if (node.dataset.opened) collapse(node, t('elicit.opened'));
  }
}

/**
 * The run ended (done, failed or stopped) and no call of it waits any more:
 * a card still open was closed by that, whose word may not have reached this
 * page — a Stop ends the page's stream first.
 */
export function closeElicitations() {
  elicitationCallEnded();
  for (const node of openCards()) {
    const id = node.dataset.elicitId;
    if (id) resolveElicitation({ id, action: 'cancel', cause: 'cancel' });
  }
}

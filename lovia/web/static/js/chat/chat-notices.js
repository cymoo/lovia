// A user turn's text, and the cards for the turns no one typed: a task's
// report, a background command's exit, the runner's own words.
import { t } from '../core/i18n.js';
import { store } from '../core/store.js';
import { fmtElapsed } from '../core/elapsed.js';
import { reportOf } from './subagent-report.js';
import { processExitsOf } from './process-notice.js';
import { icon } from '../ui/icons.js';
import { renderMarkdownInto } from '../core/util.js';
import { appendBubbleContent, highlightCode } from './chat-dom.js';

/**
 * A user turn's text. A background task's report draws as a collapsed card,
 * the turn marked `lv-report`: it stays a user turn for refs and rewinds (it
 * is one in the transcript), but no one typed it — ↑ recall and the edit
 * pencil skip it, and it carries no message actions.
 * @param {HTMLElement} turn
 * @param {Element | null} bubble
 * @param {string} text
 * @param {string | null} [origin] Who produced the turn, when its record says.
 */
export function appendUserText(turn, bubble, text, origin) {
  const report = reportOf(text, origin);
  if (report) {
    turn.classList.add('lv-report');
    appendBubbleContent(bubble, makeReportCard(report));
    return;
  }
  const exits = processExitsOf(text, origin);
  if (exits) {
    // A background command that ended on its own, told to the model so it
    // can carry on: one card per command, like a report.
    turn.classList.add('lv-report');
    for (const exit of exits) appendBubbleContent(bubble, makeExitCard(exit));
    return;
  }
  if (origin === 'runtime') {
    // The runner's own words to the model — an output guardrail's feedback,
    // an output-repair request. Like a report, a turn no one typed: a notice
    // across the column, with no actions.
    turn.classList.add('lv-report', 'lv-runtime');
    appendBubbleContent(
      bubble,
      makeNoticeCard({ glyph: 'rotate-ccw', title: t('chat.sentBack'), text, plain: true }),
    );
    return;
  }
  const body = document.createElement('div');
  body.className = 'lv-body';
  body.textContent = text;
  appendBubbleContent(bubble, body);
}

/**
 * @param {import('./subagent-report.js').SubagentReport} r
 * @returns {HTMLElement}
 */
function makeReportCard(r) {
  // The task's run-scoped id (t1) and agent are the model's words, not the
  // user's: left out.
  const meta = document.createElement('span');
  meta.className = 'lv-report-meta';
  meta.textContent = fmtElapsed(r.elapsed);
  const status = document.createElement('span');
  status.className = `lv-context-trigger lv-context-trigger--${r.ok ? 'proactive' : 'reactive'}`;
  status.textContent = t(r.ok ? 'task.completed' : 'task.failed');
  return makeNoticeCard({
    glyph: 'bot',
    title: t('report.title'),
    marks: [meta, status],
    text: r.body,
  });
}

/**
 * What the command was for (the title the model gave it) under the head,
 * opening to the command itself. Exit 0 reads as done; anything else names
 * its code, in the failure tone.
 * @param {import('./process-notice.js').ProcessExit} exit
 * @returns {HTMLElement}
 */
function makeExitCard(exit) {
  const marks = [];
  if (exit.code !== null) {
    const status = document.createElement('span');
    const ok = exit.code === 0;
    status.className = `lv-context-trigger lv-context-trigger--${ok ? 'proactive' : 'reactive'}`;
    status.textContent = ok ? t('task.completed') : t('process.exitCode', { code: exit.code });
    marks.push(status);
  }
  const command = `$ ${exit.command}`;
  const named = exit.title !== exit.command;
  const card = makeNoticeCard({
    glyph: 'terminal',
    title: t('process.title'),
    marks,
    text: command,
    preview: named ? exit.title : undefined,
    plain: true,
  });
  card.classList.add('lv-process-card');
  return card;
}

/**
 * A notice card for a turn no one typed: a titled head with the text's first
 * line under it, opening to the whole text. Text that is that one line has
 * nothing more to open to, and none at all leaves the head alone.
 * @param {{ glyph: string, title: string, marks?: HTMLElement[], text: string, preview?: string, plain?: boolean }} opts
 *   `plain`: the text is shown as written (what a program said to the model),
 *   not rendered as Markdown. `preview`: the line under the head, when it is
 *   not the text's first (the text then always opens).
 * @returns {HTMLElement}
 */
function makeNoticeCard({ glyph, title, marks = [], text, preview: headline, plain = false }) {
  // The head is the toggle: what it shows stays put when the text opens
  // under it.
  const card = document.createElement('details');
  card.className = 'lv-context-notice lv-report-card';
  const head = document.createElement('summary');
  const row = document.createElement('div');
  row.className = 'lv-context-row';
  row.innerHTML = icon(glyph, { size: 13, cls: 'lv-context-icon' });
  const name = document.createElement('span');
  name.className = 'lv-context-title';
  name.textContent = title;
  row.append(name, ...marks);
  head.append(row);
  card.append(head);
  const lines = text.split('\n').filter((line) => line.trim());
  if (!lines.length) {
    card.classList.add('lv-report-empty');
    head.addEventListener('click', (e) => e.preventDefault()); // nothing to open
    return card;
  }
  const preview = document.createElement('div');
  preview.className = 'lv-context-detail lv-report-preview';
  // Its first line as words: no heading, list or emphasis marks.
  preview.textContent =
    headline ??
    (plain ? lines[0].trim() : lines[0].replace(/^[\s#>*+-]+/, '').replace(/[*_`]/g, ''));
  head.append(preview);
  if (plain && lines.length === 1 && headline === undefined) {
    // All of it is on show already, wrapped rather than cut short.
    card.classList.add('lv-report-empty', 'lv-report-whole');
    head.addEventListener('click', (e) => e.preventDefault());
    return card;
  }
  const chevron = document.createElement('span');
  chevron.className = 'lv-report-chevron';
  chevron.innerHTML = icon('chevron-down', { size: 14 });
  row.append(chevron);
  const body = document.createElement('div');
  body.className = 'lv-report-body lv-body';
  card.append(body);
  // Rendered on first open: a report runs to thousands of characters.
  card.addEventListener('toggle', () => {
    if (!card.open || body.childNodes.length) return;
    if (plain) {
      body.classList.add('lv-report-plain');
      body.textContent = text.trim();
      return;
    }
    renderMarkdownInto(body, text, { agent: store.agent });
    highlightCode(body);
  });
  return card;
}

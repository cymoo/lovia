// A user turn's text, and the cards for the turns no one typed: a task's
// report, a background command's exit, the runner's own words. What a card
// shows is notice-card.js's to decide, notice-card-view.js's to draw.
import { t } from '../core/i18n.js';
import { store } from '../core/store.js';
import { messageOf, reportOf } from './subagent-report.js';
import { processExitsOf } from './process-notice.js';
import { renderMarkdownInto } from '../core/util.js';
import { appendBubbleContent, highlightCode } from './chat-dom.js';
import { exitCard, messageCard, reportCard, runtimeCard } from './notice-card.js';
import { noticeCard } from './notice-card-view.js';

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
    appendBubbleContent(bubble, noticeCard(reportCard(report, t), markdown));
    return;
  }
  const message = messageOf(text, origin);
  if (message) {
    // A running task's word to the agent: a card like a report's, with no
    // outcome — the task goes on — and a way to the task.
    turn.classList.add('lv-report');
    const task = (store.currentTasks || []).find((s) => s.spawn_id === message.spawnId);
    appendBubbleContent(bubble, noticeCard(messageCard(message, t, task?.title), markdown));
    return;
  }
  const exits = processExitsOf(text, origin);
  if (exits) {
    // A background command that ended on its own, told to the model so it
    // can carry on: one card per command, like a report.
    turn.classList.add('lv-report');
    for (const exit of exits) appendBubbleContent(bubble, noticeCard(exitCard(exit, t), markdown));
    return;
  }
  if (origin === 'runtime') {
    // The runner's own words to the model — an output guardrail's feedback,
    // an output-repair request. Like a report, a turn no one typed: a notice
    // across the column, with no actions.
    turn.classList.add('lv-report', 'lv-runtime');
    appendBubbleContent(bubble, noticeCard(runtimeCard(text, t), markdown));
    return;
  }
  const body = document.createElement('div');
  body.className = 'lv-body';
  body.textContent = text;
  appendBubbleContent(bubble, body);
}

/** A card's text as Markdown, its code highlighted. @param {HTMLElement} body @param {string} text */
function markdown(body, text) {
  renderMarkdownInto(body, text, { agent: store.agent });
  highlightCode(body);
}

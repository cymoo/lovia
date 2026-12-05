// notice-card.js — what the card for a turn no one typed shows (a task's
// report, a background command's exit, the runner's own words), as plain
// functions. No DOM: chat-notices.js calls these, and so do the unit tests;
// notice-card-view.js draws the result.
import { fmtElapsed } from '../core/elapsed.js';

/** @typedef {(key: string, vars?: Record<string, unknown>) => string} Translate */

/**
 * A notice card: a titled head with marks beside the title (`cls`, `text`),
 * opening to `text`.
 * @typedef {object} NoticeSpec
 * @property {string} glyph
 * @property {string} title
 * @property {{ cls: string, text: string }[]} marks
 * @property {string} text
 * @property {string} [preview] The line under the head, when it is not the
 *   text's first (the text then always opens).
 * @property {boolean} [plain] The text is shown as written (what a program
 *   said to the model), not rendered as Markdown.
 * @property {boolean} [process] A background command's card.
 * @property {{ label: string, spawnId: string }} [task] A link in the head to
 *   the task a card is from, by its spawn id.
 */

/**
 * A status mark, in the done or the failure tone — the failure in the
 * Background tab's danger red, as there.
 * @param {boolean} ok @param {string} text
 */
const status = (ok, text) => ({
  cls: `lv-context-trigger lv-context-trigger--${ok ? 'proactive' : 'failed'}`,
  text,
});

/**
 * A task's report. Its run-scoped id (t1) and agent are the model's words,
 * not the user's: left out.
 * @param {import('./subagent-report.js').SubagentReport} r
 * @param {Translate} t
 * @returns {NoticeSpec}
 */
export function reportCard(r, t) {
  return {
    glyph: 'bot',
    title: t('report.title'),
    marks: [
      { cls: 'lv-report-meta', text: fmtElapsed(r.elapsed) },
      status(r.ok, t(r.ok ? 'task.completed' : 'task.failed')),
    ],
    text: r.body,
  };
}

/**
 * What a running task sent the chat's agent: from the task, not its report —
 * no outcome mark. Named by its id (the message's own words say t1), and by
 * its chat's title when the page knows the task.
 * @param {import('./subagent-report.js').SubagentMessage} m
 * @param {Translate} t
 * @param {string | null} [title] The task chat's title.
 * @returns {NoticeSpec}
 */
export function messageCard(m, t, title) {
  return {
    glyph: 'message-circle',
    title: t('message.title', { id: m.id }),
    marks: title ? [{ cls: 'lv-report-meta', text: title }] : [],
    text: m.body,
    task: { label: t('bg.viewTask'), spawnId: m.spawnId },
  };
}

/**
 * A background command's exit: what it was for (the title the model gave
 * it) under the head, opening to the command itself. Exit 0 reads as done;
 * anything else is a failure naming its code, worded as the Background tab
 * words it; an unknown code, no mark. (A command the user stopped sends no
 * notice: no card.)
 * @param {import('./process-notice.js').ProcessExit} exit
 * @param {Translate} t
 * @returns {NoticeSpec}
 */
export function exitCard(exit, t) {
  const ok = exit.code === 0;
  return {
    glyph: 'terminal',
    title: t('process.title'),
    marks:
      exit.code === null
        ? []
        : [status(ok, ok ? t('task.completed') : t('bg.exitCode', { code: exit.code }))],
    text: `$ ${exit.command}`,
    preview: exit.title !== exit.command ? exit.title : undefined,
    plain: true,
    process: true,
  };
}

/**
 * The runner's own words to the model — an output guardrail's feedback, an
 * output-repair request — shown as written.
 * @param {string} text
 * @param {Translate} t
 * @returns {NoticeSpec}
 */
export function runtimeCard(text, t) {
  return { glyph: 'rotate-ccw', title: t('chat.sentBack'), marks: [], text, plain: true };
}

/**
 * What the card's head shows, and whether it opens: the text's first line
 * under the head. Text that is that one line has nothing more to open to
 * (`whole`), and none at all leaves the head alone (`empty`).
 * @param {NoticeSpec} spec
 * @returns {{ preview: string | null, opens: boolean, empty: boolean, whole: boolean }}
 */
export function noticeFace(spec) {
  const lines = spec.text.split('\n').filter((line) => line.trim());
  if (!lines.length) return { preview: null, opens: false, empty: true, whole: false };
  // Its first line as words: no heading, list or emphasis marks.
  const preview =
    spec.preview ??
    (spec.plain ? lines[0].trim() : lines[0].replace(/^[\s#>*+-]+/, '').replace(/[*_`]/g, ''));
  // All of it on show already, wrapped rather than cut short.
  const whole = !!spec.plain && lines.length === 1 && spec.preview === undefined;
  return { preview, opens: !whole, empty: whole, whole };
}

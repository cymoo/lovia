// The ask_human question card: built from the parked call, answered over
// POST /api/chat/answer, settled when answered or expired, marked paused when
// the run suspends on it. Where it goes is chat.js's (at the cursor, or in a
// history redraw); this imports nothing of chat.js.
import { api } from '../core/api.js';
import { t } from '../core/i18n.js';
import { store } from '../core/store.js';
import { cloneTemplate } from '../core/util.js';
import { toast } from '../ui/toast.js';
import { promptEl } from './chat-dom.js';
import { invalidateView } from './chat-view-state.js';

// ---- ask_human: interactive question card ------------------------------
// The run is parked on the ask_human tool call; this card answers it over
// POST /api/chat/answer. The plain tool card still shows the raw call — this
// card is the interaction, resolved either by the user or by the call's
// result event (an answer echoed back, or a timeout/cancel error).
export const QUESTION_TOOL = 'ask_human';

function parseQuestion(args) {
  try {
    const obj = JSON.parse(args);
    if (obj && typeof obj.question === 'string') {
      const options = Array.isArray(obj.options)
        ? obj.options
            .map((o) => ({
              label: String(o?.label ?? ''),
              description: String(o?.description ?? ''),
            }))
            .filter((o) => o.label)
        : [];
      return {
        question: obj.question,
        options,
        multi: !!obj.multi_select && options.length > 0,
      };
    }
  } catch { /* not a question payload */ }
  return null;
}

export function findQuestionNode(id) {
  const escaped = window.CSS?.escape ? CSS.escape(id) : id.replace(/["\\]/g, '\\$&');
  return /** @type {HTMLElement | null} */ (
    document.querySelector(`#transcript .lv-question[data-call-id="${escaped}"]`)
  );
}

/** Freeze the card into its answered/expired end state. */
export function settleQuestion(node, answer) {
  if (!node || node.classList.contains('lv-resolved')) return;
  // As an answered approval: a redraw asks the server, none uses an older answer.
  invalidateView();
  node.classList.add('lv-resolved');
  const head = node.querySelector('.lv-question-head');
  if (head) head.textContent = answer != null ? t('question.answered') : t('question.expired');
  node.querySelector('.lv-question-options')?.remove();
  node.querySelector('.lv-question-free')?.remove();
  if (answer != null && answer.trim()) {
    const echo = document.createElement('div');
    echo.className = 'lv-question-answer';
    echo.textContent = answer;
    node.querySelector('.lv-question-text')?.after(echo);
  }
}

/** @typedef {'answered' | 'gone' | 'failed'} AnswerOutcome */

/** Each card's answer: what its options and box send, and the composer too. */
const submitters = new WeakMap();

/**
 * The open question on screen answers `text`, as its own box would: the
 * composer sends here while a question waits on the user, since a message
 * would only queue behind it. `none` when no question is open; `gone` when
 * the server had none pending (the card then shows as expired).
 * @param {string} text
 * @returns {Promise<AnswerOutcome | 'none'>}
 */
export async function answerOpenQuestion(text) {
  // Not an MCP server's card (elicitation-card.js), which shares the frame.
  const open = document.querySelectorAll(
    '#transcript .lv-question:not(.lv-resolved):not(.lv-elicit)',
  );
  const submit = open.length ? submitters.get(open[open.length - 1]) : undefined;
  return submit ? submit(text) : 'none';
}

/**
 * Build the interactive card for a parked ask_human call, or null when the
 * arguments don't parse as a question. Shared by the live event path
 * (appendQuestion) and the history/snapshot renderer, so a reloaded or
 * re-attached tab can still answer a question that is waiting server-side.
 */
export function buildQuestionCard(call) {
  const q = parseQuestion(call.arguments);
  if (!q) return null; // malformed args — the plain tool card still shows the call

  const node = cloneTemplate('tmpl-question');
  node.dataset.callId = call.id || '';
  node.querySelector('.lv-question-head').textContent = t('question.waiting');
  node.querySelector('.lv-question-text').textContent = q.question;
  const optionsBox = node.querySelector('.lv-question-options');
  const form = node.querySelector('.lv-question-free');
  const input = /** @type {HTMLTextAreaElement} */ (
    node.querySelector('.lv-question-input')
  );
  const send = node.querySelector('.lv-question-send');
  send.textContent = t('question.send');
  input.placeholder = q.options.length
    ? t('question.placeholderWithOptions')
    : t('question.placeholder');
  input.setAttribute('aria-label', t('question.answerLabel'));

  /** @returns {Promise<AnswerOutcome>} */
  const submit = async (answer) => {
    if (node.classList.contains('lv-resolved')) return 'gone';
    try {
      const sessionId = store.sessionId;
      const res = await api.answer({ session_id: sessionId, answer });
      if (res.ok) {
        settleQuestion(node, answer);
        // The answer resumed the run suspended on the question: follow it.
        const body = await res.json().catch(() => null);
        if (body?.resumed && store.sessionId === sessionId) {
          store.emit('reconnect', sessionId);
        }
        return 'answered';
      }
      if (res.status === 404) {
        // Nothing pending anymore (timed out / cancelled / answered from
        // another tab): freeze as expired; the stream's tool result tells
        // the story.
        settleQuestion(node, null);
        return 'gone';
      }
      throw new Error(String(res.status));
    } catch (err) {
      // Transient failure (network, 5xx): the question is still parked
      // server-side, so keep the card interactive for a retry.
      console.error(err);
      toast(t('question.sendFailed'), { type: 'error' });
      return 'failed';
    }
  };
  submitters.set(node, submit);

  const optionRow = (opt, el) => {
    const text = document.createElement('span');
    text.className = 'lv-question-option-label';
    text.textContent = opt.label;
    el.append(text);
    if (opt.description) {
      const desc = document.createElement('span');
      desc.className = 'lv-question-option-desc';
      desc.textContent = opt.description;
      el.append(desc);
    }
  };

  if (q.multi) {
    const boxes = [];
    for (const opt of q.options) {
      const row = document.createElement('label');
      row.className = 'lv-question-option lv-multi';
      const box = document.createElement('input');
      box.type = 'checkbox';
      box.value = opt.label;
      boxes.push(box);
      row.append(box);
      optionRow(opt, row);
      optionsBox.append(row);
    }
    const pick = document.createElement('button');
    pick.type = 'button';
    pick.className = 'lv-btn lv-btn-primary lv-question-pick';
    pick.textContent = t('question.sendSelected');
    // Multi-select convention: chosen labels joined with newlines (labels
    // are schema-enforced single-line + unique, so the join is lossless).
    pick.addEventListener('click', () => {
      const chosen = boxes.filter((b) => b.checked).map((b) => b.value);
      if (chosen.length) submit(chosen.join('\n'));
    });
    optionsBox.append(pick);
  } else {
    for (const opt of q.options) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'lv-question-option';
      btn.setAttribute(
        'aria-label',
        opt.description ? `${opt.label} — ${opt.description}` : opt.label,
      );
      optionRow(opt, btn);
      btn.addEventListener('click', () => submit(opt.label));
      optionsBox.append(btn);
    }
  }

  form.addEventListener('submit', (e) => {
    e.preventDefault();
    const text = input.value.trim();
    if (text) submit(text);
  });
  input.addEventListener('keydown', (e) => {
    // Enter sends, Shift+Enter breaks the line; never during IME composition.
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      const text = input.value.trim();
      if (text) submit(text);
    }
  });
  return node;
}

// Same neutral-ground rule as focusApprovalCard: put the keyboard on the
// question only when nothing else holds focus (the page body, or an empty
// composer) — never yank it from a search box, dialog, or draft.
export function focusQuestionCard(node) {
  if (document.querySelector('dialog[open]')) return;
  const ae = document.activeElement;
  const neutral =
    !ae ||
    ae === document.body ||
    (ae === promptEl && !promptEl.value.trim());
  if (!neutral) return;
  const target = node.querySelector('.lv-question-option, .lv-question-input');
  /** @type {HTMLElement | null} */ (target)?.focus({ preventScroll: true });
}

/**
 * The run stopped at its ask_human call `id` to wait for the answer: the
 * question card stays, says so, and answering it resumes the run.
 * @param {string} id
 */
export function suspendQuestion(id) {
  const node = findQuestionNode(id);
  if (!node || node.classList.contains('lv-resolved')) return false;
  const head = node.querySelector('.lv-question-head');
  if (head) head.textContent = t('question.paused');
  return true;
}

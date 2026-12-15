// Approvals: the words on the card and on the badge it leaves. The card is
// drawn by approval-card-view.js and placed by chat.js; what it says is
// decided here.

import { deferredTarget } from '../../render/builtin-views.js';
import { currentLang, t } from '../../core/i18n.js';
import { toolLabel } from '../../render/tool-cards.js';

/**
 * The tool a call asks to run: its own name, or for `call_mcp_tool` the
 * deferred tool it runs — what a person is asked about.
 * @param {string} name
 * @param {unknown} [args] The call's arguments (object or JSON text).
 */
export function askedTool(name, args) {
  return (name === 'call_mcp_tool' && deferredTarget(args)) || name;
}

/**
 * The card's question, by the tool's own label ("Run command?"), or by its
 * name when it has none — for `call_mcp_tool`, the tool it runs. The
 * server's reason, when there is one, goes under.
 * @param {string} name
 * @param {unknown} [args] The call's arguments (object or JSON text).
 */
export function approvalHeading(name, args) {
  const target = askedTool(name, args);
  if (target !== name) return t('approval.askTool', { name: target });
  const label = toolLabel(name);
  return label === name ? t('approval.askTool', { name }) : t('approval.ask', { label });
}

/**
 * A grant scope as a person reads it: the command for `shell:` and the tool
 * for `mcp:` (the card already says what kind it is), "read ~/notes" for a
 * path scope, and anything else — a deployer's own kinds — verbatim.
 * @param {string} scope
 */
export function scopeLabel(scope) {
  const i = scope.indexOf(':');
  const kind = scope.slice(0, i);
  const what = scope.slice(i + 1);
  if (i > 0 && what) {
    if (kind === 'shell' || kind === 'mcp') return what;
    if (kind === 'read') return t('approval.scopeRead', { path: what });
    if (kind === 'write') return t('approval.scopeWrite', { path: what });
    if (scope === 'start_session:elsewhere') return t('approval.scopeStartElsewhere');
  }
  return scope;
}

/**
 * Whether `scope` remembers a whole program — `shell:git` is every git
 * subcommand and argument (a command no rule names is offered by its first
 * word), not the one command that asked.
 * @param {string} scope
 */
function scopeIsWide(scope) {
  return /^shell:\S+$/.test(scope);
}

/**
 * A scope where it stands alone (a chip, a remembered grant): its label, with
 * " *" after a whole program — "git *" — so how far it reaches shows before
 * it is ticked.
 * @param {string} scope
 */
export function scopeTag(scope) {
  return scopeIsWide(scope) ? `${scopeLabel(scope)} *` : scopeLabel(scope);
}

/**
 * The longer word on a scope, for its tooltip: what a whole program covers,
 * else nothing.
 * @param {string} scope
 */
export function scopeReach(scope) {
  return scopeIsWide(scope) ? t('approval.scopeWide', { cmd: scopeLabel(scope) }) : '';
}

/**
 * Which of a card's scopes "always allow" will remember. Nothing is picked
 * until the user says so; the checkbox picks all of them, and each chip can
 * then be left out — so the common case stays one click, and a broad scope
 * (`python`, `git`) need not ride along with harmless ones.
 * @param {string[]} scopes the request's own, in its order
 * @param {string[]} [from] picked before: a card offered again keeps its pick
 */
export function scopePick(scopes, from = []) {
  const picked = new Set(from.filter((s) => scopes.includes(s)));
  return {
    /** @returns {'none' | 'some' | 'all'} */
    state() {
      if (picked.size === 0) return 'none';
      return picked.size === scopes.length ? 'all' : 'some';
    },
    /** @param {string} scope */
    has: (scope) => picked.has(scope),
    /** @param {boolean} on */
    setAll(on) {
      picked.clear();
      if (on) scopes.forEach((s) => picked.add(s));
    },
    /**
     * Include or leave out one scope. From nothing picked, a chip picks just
     * itself: clicking the one you want is a choice too.
     * @param {string} scope
     */
    toggle(scope) {
      if (!scopes.includes(scope)) return;
      if (picked.has(scope)) picked.delete(scope);
      else picked.add(scope);
    },
    /** The picked scopes, in the request's order. */
    picked: () => scopes.filter((s) => picked.has(s)),
  };
}

/**
 * Split the model's own summary of the call (a string `description`
 * argument, which the shell tool asks for) from the arguments that act. The
 * card shows it apart, marked as the model's words: "read-only" in a
 * description is a claim nothing checked; the command is what runs.
 * @param {string | undefined} args the call's JSON arguments
 * @returns {{ note: string | null, rest: string | undefined }}
 */
export function splitNote(args) {
  let obj;
  try {
    obj = JSON.parse(args ?? '');
  } catch {
    return { note: null, rest: args };
  }
  if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return { note: null, rest: args };
  const { description, ...rest } = obj;
  if (typeof description !== 'string' || !description.trim()) return { note: null, rest: args };
  return { note: description.trim(), rest: JSON.stringify(rest) };
}

/**
 * A `shell` call's arguments (what splitNote left) as its card shows them:
 * the command alone, plus the optional ones (workspace/tools.py `shell`) that
 * differ from their default. Null when the call is not `shell` or carries
 * anything else, so the generic rows show every argument instead.
 * @param {string} name
 * @param {string | undefined} args
 * @returns {{ command: string, cwd: string | null, timeout: number | null, background: boolean } | null}
 */
export function shellArgs(name, args) {
  if (name !== 'shell') return null;
  let obj;
  try {
    obj = JSON.parse(args ?? '');
  } catch {
    return null;
  }
  if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return null;
  // A blank description is what splitNote leaves behind; it says nothing.
  const { command, cwd = null, timeout = null, background = false, description, ...other } = obj;
  if (typeof command !== 'string' || Object.keys(other).length) return null;
  if (description != null && !(typeof description === 'string' && !description.trim())) return null;
  if (cwd !== null && typeof cwd !== 'string') return null;
  if (timeout !== null && typeof timeout !== 'number') return null;
  if (typeof background !== 'boolean') return null;
  return { command, cwd: cwd && cwd !== '.' ? cwd : null, timeout, background };
}

/**
 * The line under a shell card's command: where, how long, whether in the
 * background — only what differs from the default; empty when nothing does.
 * @param {{ cwd: string | null, timeout: number | null, background: boolean }} shell
 */
export function shellMeta({ cwd, timeout, background }) {
  const parts = [];
  if (cwd) parts.push(t('approval.cwd', { cwd }));
  // A background command is spawned without one: the timeout never applies.
  if (timeout !== null && !background) parts.push(t('approval.timeout', { n: timeout }));
  if (background) parts.push(t('approval.background'));
  return parts.join(' · ');
}

const FOLD_OVER = 20; // lines; a command this long shows whole
const FOLD_KEEP = 15; // lines shown of a longer one, so a fold hides a few at least

/**
 * A command cut for the card: whole up to FOLD_OVER lines, else its first
 * FOLD_KEEP and the count of the rest, which the card says out loud — it
 * never hides part of what runs without saying so.
 * @param {string} command
 * @returns {{ shown: string, hidden: number }}
 */
export function foldCommand(command) {
  const lines = command.replace(/\n+$/, '').split('\n');
  if (lines.length <= FOLD_OVER) return { shown: command, hidden: 0 };
  return { shown: lines.slice(0, FOLD_KEEP).join('\n'), hidden: lines.length - FOLD_KEEP };
}

/**
 * Scopes as a sentence's list, in the page language ("pwd、uname和git",
 * "pwd, uname, and git").
 * @param {string[]} scopes
 */
export function scopeList(scopes) {
  const labels = scopes.map(scopeLabel);
  try {
    return new Intl.ListFormat(currentLang(), { type: 'conjunction' }).format(labels);
  } catch {
    return labels.join(', '); // a deployer language Intl does not know
  }
}

/**
 * How a call's approval went: decided by someone (`approve` … `cancel` by a
 * stop, `superseded` by send now: a new message came first), or answered by
 * remembered approvals before anyone saw it (`auto`).
 * @typedef {'approve' | 'deny' | 'cancel' | 'superseded' | 'auto'} ApprovalOutcome
 */

/**
 * How an `approval_resolved` frame settles a request. The chat's permission
 * mode (`policy`: switched while it waited) approves or denies like a person;
 * the agent's reviewer (`reviewer`) only approves, before anyone is asked.
 * (One nobody answers in time is not settled: its run suspends on it.)
 * @param {{ approved: boolean, cause: 'user' | 'cancel' | 'policy' | 'reviewer', superseded?: boolean }} data
 * @returns {ApprovalOutcome}
 */
export function approvalOutcome(data) {
  if (data.approved) return 'approve';
  if (data.superseded) return 'superseded';
  return data.cause === 'cancel' ? 'cancel' : 'deny';
}

/** @type {Record<ApprovalOutcome, [badge: string, sentence: string]>} */
const OUTCOME_TEXT = {
  approve: ['approval.badgeApprove', 'approval.approved'],
  deny: ['approval.badgeDeny', 'approval.denied'],
  cancel: ['approval.badgeCancel', 'approval.cancelled'],
  superseded: ['approval.badgeSuperseded', 'approval.superseded'],
  auto: ['approval.badgeAuto', 'approval.badgeAuto'],
};

// An outcome this build does not know (a newer server's): read as a denial,
// which every refusal is, rather than throw while drawing the chat.
/** @param {ApprovalOutcome} outcome */
const outcomeKeys = (outcome) => OUTCOME_TEXT[outcome] ?? OUTCOME_TEXT.deny;

/** The badge's word on the tool row ("Approved", "Stopped"). @param {ApprovalOutcome} outcome */
export const badgeText = (outcome) => t(outcomeKeys(outcome)[0]);

/** The outcome as a sentence, for its tooltip and announcement. @param {ApprovalOutcome} outcome */
export const outcomeText = (outcome) => t(outcomeKeys(outcome)[1]);

/** Whether the call ran (so its own tool row appears) or was refused. @param {ApprovalOutcome} outcome */
export const ranAfter = (outcome) => outcome === 'approve' || outcome === 'auto';

/**
 * A call's badge, as its tool row shows it: the outcome, its tooltip, and the
 * call's tool and arguments (a provider may reuse a call id for another call;
 * null arguments: not known).
 * @typedef {{ name: string, arguments?: string | null, outcome: ApprovalOutcome, title: string }} ApprovalBadge
 */

/**
 * How the server kept a settled approval (a chat detail's `approvals`), as
 * the badge the live page drew for it.
 * @param {{ name: string, arguments?: string | null, outcome: ApprovalOutcome, cause?: string | null, reason?: string, scopes?: string[] }} rec
 * @returns {ApprovalBadge}
 */
export function recordedBadge({ name, arguments: args = null, outcome, cause, reason, scopes = [] }) {
  let title = ranAfter(outcome) ? '' : outcomeText(outcome);
  if (cause === 'policy') title = t('approval.byMode');
  else if (cause === 'reviewer') title = t('approval.byReviewer');
  else if (outcome === 'auto') {
    title = t('approval.autoTitle', { scope: scopes.length ? scopeList(scopes) : name });
  } else if (outcome === 'deny' && reason) title = t('approval.deniedWhy', { reason });
  return { name, arguments: args, outcome, title };
}

/**
 * Arguments as a comparable string: parsed, keys sorted — the server and a
 * provider may format the same JSON differently.
 * @param {unknown} args JSON text
 */
function argsKey(args) {
  /** @param {any} v @returns {any} */
  const sorted = (v) =>
    Array.isArray(v) ? v.map(sorted)
    : v && typeof v === 'object' ? Object.fromEntries(Object.keys(v).sort().map((k) => [k, sorted(v[k])]))
    : v;
  try {
    return JSON.stringify(sorted(JSON.parse(String(args))));
  } catch {
    return String(args);
  }
}

/**
 * Which drawn call each badge goes on, by the call itself: the last one under
 * its id — the latest settlement is the one kept — and only one of its tool
 * and, when the badge knows them, its arguments.
 * @param {any[]} entries The history, as GET /api/sessions/{id} gives it.
 * @param {Map<string, ApprovalBadge>} badges by call id
 * @returns {Map<object, ApprovalBadge>}
 */
export function badgedCalls(entries, badges) {
  /** @type {Map<string, object>} */
  const last = new Map();
  for (const it of entries) {
    for (const call of (it.role === 'assistant' && it.tool_calls) || []) {
      const badge = badges.get(call.id);
      if (!badge || (badge.name && badge.name !== call.name)) continue;
      if (badge.arguments != null && argsKey(badge.arguments) !== argsKey(call.arguments)) continue;
      last.set(call.id, call);
    }
  }
  return new Map([...last].map(([id, call]) => [call, /** @type {ApprovalBadge} */ (badges.get(id))]));
}

/**
 * The approvals the chat `chatId` should offer for its tasks, by
 * `${task}:${call}`: each of its tasks whose live run waits on one (the runs
 * snapshot's `pending_approval`), less one already answered here. A task
 * list still left from the chat before is ignored.
 *
 * `decided` holds, by task, the request answered here, whole: a snapshot
 * taken before the answer still shows it and must not bring it back, but a
 * new request — a reused call id included — is another one. An answer is
 * forgotten once the snapshot no longer shows that request, so nothing
 * depends on seeing an event in between.
 * @param {Array<{ id: string, parent_id?: string | null, title?: string | null }>} tasks
 * @param {Map<string, { pending_approval?: any }> | undefined} runs
 * @param {string | null} chatId
 * @param {Map<string, string>} decided task id → the answered request, as JSON
 * @returns {Map<string, { task: any, call: any }>}
 */
export function pendingTaskApprovals(tasks, runs, chatId, decided) {
  if (runs) {
    for (const [taskId, request] of decided) {
      const call = runs.get(taskId)?.pending_approval;
      if (!call || JSON.stringify(call) !== request) decided.delete(taskId);
    }
  }
  const want = new Map();
  for (const task of tasks) {
    if (!chatId || task.parent_id !== chatId) continue;
    const call = runs?.get(task.id)?.pending_approval;
    if (!call || decided.get(task.id) === JSON.stringify(call)) continue;
    want.set(`${task.id}:${call.id}`, { task, call });
  }
  return want;
}

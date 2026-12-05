// A background task's report, as it lands in the chat that spawned it: a user
// message the core Subagents plugin writes (`_render` in
// lovia/plugins/subagents.py) — `[subagent t1: done] agent=NAME elapsed=12s`,
// then the body. The chat draws it as a card, not as something the user said.
// Word for word with `_render`: tests/web/test_subagents.py pins the format.

const REPORT = /^\[subagent ([^\s:\]]+): (done|failed)\] agent=(.*?) elapsed=(\d+)s(?:\n([\s\S]*))?$/;

/**
 * @typedef {{ id: string, ok: boolean, agent: string, elapsed: number, body: string }} SubagentReport
 */

/**
 * The report `text` is, or null for any other message.
 * @param {string} text
 * @returns {SubagentReport | null}
 */
export function parseReport(text) {
  const m = REPORT.exec(text);
  if (!m) return null;
  return { id: m[1], ok: m[2] === 'done', agent: m[3], elapsed: Number(m[4]), body: m[5] ?? '' };
}

/**
 * The report a user message is, going by who produced it (`origin`, as the
 * server records it): a subagent's. What a person typed is never one, however
 * it reads. A record older than origins names none; there the text decides.
 * @param {string} text
 * @param {string | null} [origin]
 * @returns {SubagentReport | null}
 */
export function reportOf(text, origin) {
  return origin === 'subagent' || origin == null ? parseReport(text) : null;
}

// What a running task sends its parent (`send_to_parent`; `_sender` in
// lovia/plugins/subagents.py): `[subagent t1: message] agent=NAME spawn=ID`,
// then the text. Not a report: the task goes on.
const MESSAGE = /^\[subagent ([^\s:\]]+): message\] agent=(.*?) spawn=([0-9a-f]+)(?:\n([\s\S]*))?$/;

/**
 * @typedef {{ id: string, agent: string, spawnId: string, body: string }} SubagentMessage
 */

/**
 * The task's message a user turn is: a subagent's only, by `origin` (there
 * were no such messages before records named one).
 * @param {string} text
 * @param {string | null} [origin]
 * @returns {SubagentMessage | null}
 */
export function messageOf(text, origin) {
  if (origin !== 'subagent') return null;
  const m = MESSAGE.exec(text);
  return m ? { id: m[1], agent: m[2], spawnId: m[3], body: m[4] ?? '' } : null;
}

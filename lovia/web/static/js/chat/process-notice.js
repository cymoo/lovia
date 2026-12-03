// A background command's exit, as it lands in its chat: a user message the
// server writes (`exit_notice` in lovia/web/processes.py) when a command
// started with shell(background=true) ends on its own —
// `[process bg-1a2b3c: exited with code 1] TITLE`, then `$ COMMAND`, then a
// line telling the model how to read its output. Several exits seen at once
// come as one message, a blank line apart. The chat draws each as a card.
// Word for word with `exit_notice`: tests/web/test_process_wake.py pins it.

const NOTICE = /^\[process ([^\s:\]]+): exited with code (-?\d+|unknown)\] (.*)\n\$ (.*)\n.*$/;

/**
 * @typedef {{ id: string, code: number | null, title: string, command: string }} ProcessExit
 */

/**
 * The exits a message from a background command (`origin` "process") tells
 * of; null for anything else, or for text that is not wholly such notices.
 * @param {string} text
 * @param {string | null} [origin]
 * @returns {ProcessExit[] | null}
 */
export function processExitsOf(text, origin) {
  if (origin !== 'process') return null;
  const exits = [];
  for (const block of text.split('\n\n')) {
    const m = NOTICE.exec(block);
    if (!m) return null;
    exits.push({
      id: m[1],
      code: m[2] === 'unknown' ? null : Number(m[2]),
      title: m[3],
      command: m[4],
    });
  }
  return exits.length ? exits : null;
}

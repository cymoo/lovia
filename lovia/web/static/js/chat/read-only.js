// read-only.js — a subagent's task chat is the user's to watch, not to write
// in: what the subagent is told goes through the chat that spawned it. The
// server refuses a message there (task_chat_read_only); this is the page's
// side: one line where the message box was (the way back is the top bar's),
// and nothing that sends.
import { store } from '../core/store.js';

/** Whether the chat on screen takes no message from the user. */
export const viewOnly = () => !!store.currentParentId;

/** Swap the composer's message box for the view-only line in a task chat. */
export function initReadOnlyComposer() {
  const composer = document.getElementById('composer');
  const note = document.getElementById('read-only-note');
  if (!composer || !note) return;
  const draw = () => {
    composer.classList.toggle('lv-read-only', viewOnly());
    note.hidden = !viewOnly();
  };
  store.on('parent-id', draw);
  draw();
}

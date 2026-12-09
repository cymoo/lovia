// builtin-commands.js — the slash commands the page comes with. A command
// does something, or takes what is typed after it; what a control beside
// the composer already does in one click (the model, the mode) gets none.
// `/review` sends a code-review prompt to the assistant; `/goal` one that
// sets, drops or asks after the chat's goal; `/worktree` one that has it
// make a git worktree and start a chat on the task there.
import { store } from '../../core/store.js';
import { t } from '../../core/i18n.js';
import { canAddWorkspace, composerRoot, isRemote } from '../../core/workspaces.js';
import { registerCommand } from './commands.js';
import { sendText } from '../chat.js';
import { forkChat, openChat } from '../../sidebar/sessions.js';

const REVIEW_PROMPT = `Review the current workspace's uncommitted code changes. Inspect Git status, staged and unstaged diffs, and relevant untracked source files. Read surrounding code as needed to verify each finding. If there are no changes or you cannot inspect them, say so and stop.

Report only concrete, actionable problems introduced by the changes. Skip style nits, speculation, and unrelated pre-existing issues. List findings from most to least severe. For each, give its priority, the changed file and line, and a brief explanation of when it causes a problem and why it matters.

Finish with a brief overall assessment. If there are no actionable findings, say so. This is a read-only review: do not modify files or apply fixes.`;

/** The composer's agent, as the server describes it. */
function agent() {
  return store.agents.find((a) => a.name === store.agent);
}

/** Whether the composer's agent has a workspace to review. */
function hasWorkspace() {
  return !!agent()?.workspace;
}

/**
 * What `/goal …` sends: the goal lives in the chat's transcript, so setting,
 * dropping and asking after it are all the assistant's to do (web/goal.py).
 * @param {string} args
 */
function goalPrompt(args) {
  if (!args) return 'Read the current goal with get_goal, and say where it stands.';
  if (args.toLowerCase() === 'clear') {
    return 'Drop the current goal: mark it cancelled with update_goal.';
  }
  return `Goal: ${args}\n\nRecord this goal with update_goal, then keep working until it is met.`;
}

/**
 * What `/worktree <task>` sends. lovia keeps no record of worktrees: the
 * assistant makes one with its shell, under the chat's own approvals, and
 * starts the new chat there (`start_session`'s `workspace`). The name ends in
 * random characters so a path is never used twice — an old chat or schedule
 * bound to a removed worktree must not wake up in another one's files.
 * @param {string} task
 */
function worktreePrompt(task) {
  return `Do not start on the task below yourself. Hand it to a new chat that works in a fresh git worktree of this repository:

1. Check first. If a check fails, say which one and stop without creating anything: you have the start_session tool; this directory is inside a git repository whose HEAD is a commit (\`git rev-parse --show-toplevel --show-prefix HEAD\`).
2. Pick a name: two or three lower-case words from the task joined by hyphens, then a hyphen and four random hex characters, like \`fix-login-redirect-3fa9\`. Never reuse a name.
3. Create the worktree beside the repository, on a new branch: \`git worktree add -b lovia/<name> "<top>.worktrees/<name>" HEAD\`, where <top> is the repository's top-level directory.
4. The new chat's directory is the worktree. If this chat works in a subdirectory of the repository (a non-empty prefix) and the same subdirectory exists in the worktree, it is that subdirectory instead.
5. Call start_session with \`workspace\` set to that directory's absolute path, a short \`title\`, and an \`instruction\` that stands on its own. Begin the instruction by saying: this is a git worktree of <top> on branch lovia/<name>, started from its committed HEAD; uncommitted changes, git-ignored files such as .env, and installed dependencies were not brought over, so set up what the task needs. Then give the task in full, with whatever it depends on from this conversation.
6. Only after start_session returns, tell the user in two or three lines: the chat has started, the worktree's path and branch, and that uncommitted changes, ignored files and dependencies stayed behind. If start_session fails or is denied, say so, give the path and branch of the worktree that now exists, and stop.

Task: ${task}`;
}

/**
 * Whether a chat here could be handed a worktree: the assistant starts chats
 * of its own, chats may open other folders, and this one's is on this
 * machine (a path made by a remote shell names another machine's disk).
 */
function canWorktree() {
  const root = composerRoot();
  return !!agent()?.start_session && canAddWorkspace() && !!root && !isRemote(root);
}

/** An open chat that is listed (a task chat has no branch). */
function listedChat() {
  const s = openChat();
  return s && !s.parent_id ? s : null;
}

/** A task chat takes no message, so none of the commands that send one. */
function takesMessages() {
  return !openChat()?.parent_id;
}

export function initBuiltinCommands() {
  registerCommand('review', {
    description: t('command.review'),
    when: () => hasWorkspace() && takesMessages(),
    run: () => sendText(REVIEW_PROMPT),
  });
  registerCommand('branch', {
    description: t('command.branch'),
    when: () => !!listedChat(),
    run: () => void forkChat(listedChat().id),
  });
  registerCommand('goal', {
    description: t('command.goal'),
    argument: t('command.goalArgument'),
    when: () => !!agent()?.goal && takesMessages(),
    run: ({ args }) => sendText(goalPrompt(args)),
  });
  registerCommand('worktree', {
    description: t('command.worktree'),
    argument: t('command.worktreeArgument'),
    when: () => canWorktree() && takesMessages(),
    run: ({ args }) => {
      if (!args) throw new Error(t('command.worktreeNeedsTask'));
      return sendText(worktreePrompt(args));
    },
  });
}

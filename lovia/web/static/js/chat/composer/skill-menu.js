// The composer's `/` menu: typing `/` at the very start of a message offers
// the page's commands (commands.js), then the chat's skills, filtered as you
// type. Picking a skill puts `/name ` there, and the text is sent as typed —
// the Skills prompt tells the model what a leading `/name` means, so the
// server expands nothing. Picking a command runs it, keeping any text after
// its name for the next message, or leaves `/name ` for the argument it
// takes; a command is never sent.
import { api } from '../../core/api.js';
import { store } from '../../core/store.js';
import { t } from '../../core/i18n.js';
import { draftWorkspaceRoot } from '../../core/workspaces.js';
import { html } from '../../ui/preact-html.js';
import { initCompleter } from './composer-complete.js';
import { listCommands, runCommand } from './commands.js';

/** @typedef {{ name: string, description: string }} SkillInfo */
/** A row of the menu: a skill, or a command (`argument`: what it takes). @typedef {SkillInfo & { command?: boolean, argument?: string }} SlashItem */

// What the Skills prompt rule recognizes: a skill name (letters, digits,
// `-`/`_` between them) right after a `/` that opens the message.
const SLASH = /^\/([A-Za-z0-9_-]*)$/;
// The whole `/name` token opening `text`, past the caret too.
const tokenEnd = (/** @type {string} */ text) => /^\/[A-Za-z0-9_-]*/.exec(text)?.[0].length ?? 0;

/**
 * The name being typed when the caret sits in a `/name` that opens the
 * message, else null. Only from the very first character — the rule the
 * model follows ignores a `/name` anywhere else.
 * @param {string} text
 * @param {number} caret
 * @returns {string | null}
 */
export function slashQuery(text, caret) {
  const m = SLASH.exec(text.slice(0, caret));
  return m ? m[1] : null;
}

/**
 * The skills matching `query`, case-insensitively: names that start with it
 * first, then those that only contain it — each group in catalog order.
 * @param {SkillInfo[]} skills
 * @param {string} query
 * @returns {SkillInfo[]}
 */
export function matchSkills(skills, query) {
  const q = query.toLowerCase();
  const starts = [];
  const contains = [];
  for (const s of skills) {
    const name = s.name.toLowerCase();
    if (name.startsWith(q)) starts.push(s);
    else if (name.includes(q)) contains.push(s);
  }
  return [...starts, ...contains];
}

/**
 * `text` with the `/name` token that opens it replaced by `/<name> `, and
 * where the caret goes: after that space.
 * @param {string} text
 * @param {string} name
 * @returns {{ text: string, caret: number }}
 */
export function insertSkill(text, name) {
  const rest = text.slice(tokenEnd(text)).replace(/^[ \t]/, '');
  const head = `/${name} `;
  return { text: head + rest, caret: head.length };
}

/**
 * The menu's rows: the commands on offer, then the skills — less any skill a
 * command's name hides (a `/name` that is a command never reaches the model).
 * @param {{ name: string, description: string, argument?: string }[]} commands
 * @param {SkillInfo[]} skills
 * @returns {SlashItem[]}
 */
export function slashItems(commands, skills) {
  const taken = new Set(commands.map((c) => c.name));
  return [
    ...commands.map((c) => ({ ...c, command: true })),
    ...skills.filter((s) => !taken.has(s.name)),
  ];
}

/**
 * What tells a row from the others: a command and a skill may share a name.
 * @param {SlashItem} item
 */
export function slashKey(item) {
  return `${item.command ? 'command' : 'skill'}:${item.name}`;
}

/**
 * The rows matching `query`: each group keeps its place, commands first,
 * whatever matched best.
 * @param {SlashItem[]} items
 * @param {string} query
 * @returns {SlashItem[]}
 */
export function matchSlash(items, query) {
  return [
    ...matchSkills(items.filter((i) => i.command), query),
    ...matchSkills(items.filter((i) => !i.command), query),
  ];
}

/**
 * Whether picking `item` runs it: a command that takes nothing.
 * @param {SlashItem} item
 */
export function runsOnPick(item) {
  return !!item.command && !item.argument;
}

/**
 * What picking `item` leaves in `text`: for a command that runs on the
 * pick, what followed the `/name` token (less one space), the caret at its
 * start, for the next message; else `/name ` for the rest of the message.
 * @param {string} text
 * @param {SlashItem} item
 * @returns {{ text: string, caret: number }}
 */
export function insertSlash(text, item) {
  if (!runsOnPick(item)) return insertSkill(text, item.name);
  return { text: text.slice(tokenEnd(text)).replace(/^\s/, ''), caret: 0 };
}

/**
 * This opening's list: the page's commands, then the chat's skills, fetched
 * afresh (a skill added on disk, another chat's or agent's list). The
 * commands need no server: they are offered even when the skills can't be
 * listed.
 */
export async function loadSlash() {
  const where = store.sessionId
    ? { session_id: store.sessionId }
    : { agent: store.agent || undefined, root: draftWorkspaceRoot() || undefined };
  const skills = await api.listSkills(where).catch(() => []);
  return { items: slashItems(listCommands(), skills) };
}

/**
 * Wire the menu to the composer's textarea.
 * @param {HTMLTextAreaElement | null} input
 */
export function initSkillMenu(input) {
  if (!input) return;
  /** @type {import('./composer-complete.js').CompleterSpec<SlashItem>} */
  const spec = {
    id: 'lv-skill-menu',
    className: 'lv-skill-menu',
    label: () => t('composer.slash'),
    query: slashQuery,
    load: loadSlash,
    match: matchSlash,
    key: slashKey,
    group: (item) => t(item.command ? 'composer.commands' : 'composer.skills'),
    row: (item) => html`
      <span class="lv-popup-menu-label">
        /${item.name}
        ${item.argument ? html`<span class="lv-complete-menu-arg"> ${item.argument}</span>` : null}
      </span>
      <span class="lv-complete-menu-desc">${item.description}</span>
    `,
    insert: (text, _caret, item) => insertSlash(text, item),
    picked(item) {
      if (runsOnPick(item)) void runCommand(item.name, '', store.sessionId);
    },
  };
  initCompleter(input, spec);
}

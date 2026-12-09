// How lovia's built-in tools read on their cards: "Read file a.md" instead of
// `read_file (path: a.md)`, and the short label an activity group's digest
// uses. Registered as defaults (tool-cards.js setDefaultCard), so any tool
// card a deployer registers — the '*' fallback included — still wins. A call whose
// arguments don't fit (a renamed or look-alike tool) keeps the plain
// `name(args)` line.

import { t } from '../core/i18n.js';
import { icon } from '../ui/icons.js';
import { setDefaultCard } from './tool-cards.js';

/** The event a started chat's card fires to open it (sidebar/navigate.js listens). */
export const OPEN_SESSION_EVENT = 'lovia-open-session';

/** @param {unknown} v */
const str = (v) => (typeof v === 'string' && v.trim() ? v.replace(/\s+/g, ' ').trim() : null);
/** @param {unknown} v */
const quoted = (v) => (str(v) ? `“${str(v)}”` : null);

/**
 * The parts of a tool's line: its label key, and what it acted on (from the
 * arguments; null when they lack it, which keeps the default line).
 * @type {Record<string, [string, ((args: any) => string | null) | null]>}
 */
const TOOLS = {
  read_file: ['toolview.readFile', (a) => str(a.path)],
  write_file: ['toolview.writeFile', (a) => str(a.path)],
  edit_file: ['toolview.editFile', (a) => str(a.path)],
  // A listing (list_versions) restores nothing: the default line.
  restore_file: ['toolview.restoreFile', (a) => (a.list_versions ? null : str(a.path))],
  view_image: ['toolview.viewImage', (a) => str(a.path)],
  describe_image: ['toolview.describeImage', (a) => str(a.path)],
  // `.` is the workspace root, as an omitted path is: the bare label for both.
  list_files: ['toolview.listFiles', (a) => str(a.path)?.replace(/^\.\/?$/, '') ?? ''],
  grep_files: ['toolview.grepFiles', (a) => quoted(a.pattern)],
  read_process_output: ['toolview.processOutput', (a) => str(a.process_id)],
  kill_process: ['toolview.killProcess', (a) => str(a.process_id)],
  web_search: ['toolview.webSearch', (a) => quoted(a.query)],
  web_fetch: ['toolview.webFetch', (a) => str(a.url)],
  // Retired tool names: older chats still hold their calls.
  read_page: ['toolview.webFetch', (a) => str(a.url)],
  http_request: ['toolview.http', (a) => str(a.url) && `${str(a.method) ?? 'GET'} ${str(a.url)}`],
  recall: ['toolview.recall', (a) => quoted(a.query)],
  remember: ['toolview.remember', (a) => quoted(a.fact)],
  forget: ['toolview.forget', (a) => quoted(a.fact)],
  now: ['toolview.now', null],
  show_table: ['toolview.table', (a) => str(a.title) ?? ''],
  show_html: ['toolview.page', (a) => str(a.title) ?? ''],
  show_chart: ['toolview.chart', (a) => chartTitle(a.option) ?? ''],
  start_session: ['toolview.startSession', (a) => quoted(a.title) ?? ''],
  // The question card beside it shows the question.
  ask_human: ['toolview.askHuman', null],
  // Background tasks (the Subagents plugin). A task is named by its prompt's
  // first line, as its row in the Background tab is.
  spawn_subagent: ['toolview.spawnTask', (a) => quoted(String(a.prompt ?? '').split('\n')[0])],
  wait_subagents: ['toolview.waitTasks', null],
  send_to_subagent: ['toolview.messageTask', (a) => str(a.id)],
  cancel_subagent: ['toolview.stopTask', (a) => str(a.id)],
  // A deferred MCP server's tools: found, then called through one tool.
  search_mcp_tools: ['toolview.searchMcp', (a) => quoted(a.query)],
};

/**
 * The tool a `call_mcp_tool` call runs, from its arguments (an object, or
 * the JSON text a card holds); null when they don't name one.
 * @param {unknown} args
 * @returns {string | null}
 */
export function deferredTarget(args) {
  if (typeof args === 'string') {
    try {
      args = JSON.parse(args);
    } catch {
      return null;
    }
  }
  return args && typeof args === 'object' ? str(/** @type {any} */ (args).tool) : null;
}

/** @param {any} option An ECharts option: `title` is an object or a list. */
function chartTitle(option) {
  const title = Array.isArray(option?.title) ? option.title[0] : option?.title;
  return str(title?.text);
}

/**
 * The card line for a call of a built-in tool, or null for the default.
 * @param {string} name
 * @param {unknown} args
 * @returns {string | null}
 */
export function builtinSummary(name, args) {
  if (name === 'shell') return shellSummary(args);
  // Reads as the tool it runs, as that tool's own card would.
  if (name === 'call_mcp_tool') return deferredTarget(args);
  // Own keys only: a tool may be named `constructor`.
  const spec = Object.hasOwn(TOOLS, name) ? TOOLS[name] : null;
  if (!spec) return null;
  const [key, subject] = spec;
  if (!subject) return t(key);
  if (!args || typeof args !== 'object') return null;
  const what = subject(args);
  if (what === null) return null;
  return what ? `${t(key)} ${what}` : t(key);
}

// A shell card reads as what the command does when the model said so (its
// `description`), with the command line beneath it (tools.js); otherwise as
// the command line itself.
/** @param {unknown} args */
function shellSummary(args) {
  if (!args || typeof args !== 'object') return null;
  const line = commandLine(args);
  return line && (str(/** @type {any} */ (args).description) ?? line);
}

/**
 * A shell call's command as one `$ …` line, or null without one.
 * @param {any} args
 * @returns {string | null}
 */
export function commandLine(args) {
  const line = str(args?.command);
  return line && `$ ${line}`;
}

// What shell answers for a command it moved to the background at its timeout
// (workspace/tools.py _render_moved): tests/web pins it.
const MOVED_PROCESS = /^moved to background as process (\S+) \(pid \d+\)(?: after (\d+(?:\.\d+)?)s)?/;

/**
 * A shell result that says its command was moved to the background: the
 * process, how long the call had waited, and the output that came before.
 * @param {string} result
 * @returns {{ id: string, seconds: number | null, text: string } | null}
 */
export function movedToBackground(result) {
  const m = MOVED_PROCESS.exec(result);
  if (!m) return null;
  const nl = result.indexOf('\n');
  const text = nl < 0 ? '' : result.slice(nl + 1).replace(/^--- output so far ---\n/, '');
  return {
    id: m[1],
    seconds: m[2] ? Number(m[2]) : null,
    text: text === '(no output so far)' ? '' : text,
  };
}

/**
 * "Moved to the background after 5 min".
 * @param {number | null} seconds
 */
export function movedNote(seconds) {
  if (seconds === null) return t('bg.moved');
  if (seconds < 60) return t('bg.movedSec', { n: seconds });
  return t('bg.movedMin', { n: Math.round(seconds / 6) / 10 });
}

/**
 * The chat a start_session call opened, from its result.
 * @param {string | undefined} result
 * @returns {{ session_id: string, title?: string } | null}
 */
function startedChat(result) {
  try {
    const chat = JSON.parse(result ?? '');
    return typeof chat?.session_id === 'string' ? chat : null;
  } catch {
    return null;
  }
}

// The card of a chat start_session opened is the way there. A view draws a
// card's body in every state, so a failed call shows its error here.
/** @type {LoviaToolCard['render']} */
function renderStartedChat(el, tool) {
  el.replaceChildren();
  if (tool.isError) {
    const notice = document.createElement('div');
    notice.className = 'lv-tool-ui-notice';
    notice.textContent = tool.result ?? '';
    el.append(notice);
    return;
  }
  const chat = startedChat(tool.result);
  if (!chat) return;
  const open = document.createElement('button');
  open.type = 'button';
  open.className = 'lv-btn lv-btn-ghost lv-btn-sm lv-chat-link';
  open.innerHTML = icon('square-pen', { size: 14 });
  const title = document.createElement('span');
  title.textContent = chat.title || t('session.newChat');
  open.append(title);
  open.insertAdjacentHTML('beforeend', icon('chevron-right', { size: 14 }));
  open.title = t('toolview.openChat');
  open.addEventListener('click', () => {
    open.dispatchEvent(
      new CustomEvent(OPEN_SESSION_EVENT, { bubbles: true, detail: chat.session_id }),
    );
  });
  el.append(open);
}

const LABELS = { shell: 'toolview.shell', call_mcp_tool: 'toolview.callMcp' };
for (const name of [...Object.keys(LABELS), ...Object.keys(TOOLS)]) {
  const key = Object.hasOwn(LABELS, name) ? LABELS[name] : TOOLS[name][0];
  setDefaultCard(name, {
    summary: (tool) => builtinSummary(tool.name, tool.args),
    render: name === 'start_session' ? renderStartedChat : undefined,
    label: () => t(key),
  });
}

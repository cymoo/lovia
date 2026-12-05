// mcp-pane.js — what Settings → MCP decides, as plain functions of the masked
// config (GET /api/config), a project's listing (GET /api/config/project/mcp)
// and the editor's text. No DOM: the pane (mcp-pane-view.js) calls these, and
// so do the unit tests.
import { optionsOf, soleServer } from './mcp-options.js';

/** @typedef {{ ok: boolean, at: number, tools: string[], error: string | null }} McpStatus */
/** @typedef {{ name: string, enabled: boolean, transport: 'stdio' | 'http', command: string | null, args: string[], url: string | null, spec: Record<string, any>, status: McpStatus | null, projects: string[] }} McpServer */
/** One the project's .mcp.json names. @typedef {{ name: string, spec: any, state: 'on' | 'off' | 'pending', error: string | null, status: McpStatus | null }} OwnServer */
/** A global server as the project has it. @typedef {{ name: string, on: boolean, enabled: boolean, replaced: boolean }} Here */
/** @typedef {{ project: string | null, local: boolean, error: string | null, servers: OwnServer[], global: Here[] }} Listing */
/** The scope on screen; `root` undefined: the server's one directory. @typedef {{ layer: 'global' | 'project', root: string | undefined }} Pick */
/** @typedef {(key: string, vars?: Record<string, unknown>) => string} Translate */

export const EXAMPLE = `{
  "mcpServers": {
    "filesystem": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-filesystem", "/path/to/dir"]
    },
    "docs": {
      "type": "http",
      "url": "https://example.com/mcp",
      "headers": { "Authorization": "Bearer <token>" }
    }
  }
}`;

/**
 * Where the pane opens: on `start`'s project when it names one, else on every
 * project's, with the project picked being the one the page works in.
 * @param {{ root: string | undefined }[]} projects Empty: no project scope.
 * @param {string | undefined} start
 * @param {string | undefined} here The directory the page works in.
 * @returns {Pick}
 */
export function startPick(projects, start, here) {
  return {
    layer: start && projects.length ? 'project' : 'global',
    root: (projects.find((p) => p.root === (start ?? here)) ?? projects[0])?.root,
  };
}

/** What a server runs or where it is, on one line. @param {McpServer} s */
export function target(s) {
  return s.transport === 'stdio' ? [s.command, ...s.args].join(' ') : s.url || '';
}

/** The same of an entry as a .mcp.json writes it. @param {any} spec */
export function specTarget(spec) {
  if (!spec || typeof spec !== 'object') return '';
  if (typeof spec.command === 'string') {
    return [spec.command, ...(Array.isArray(spec.args) ? spec.args : [])].join(' ');
  }
  return String(spec.url ?? spec.httpUrl ?? spec.serverUrl ?? '');
}

/**
 * A server's row in the list.
 * @typedef {object} RowView
 * @property {boolean} on What its switch says.
 * @property {string[]} badges How it connects, how this scope differs, deferred tools.
 * @property {string} target
 * @property {string | null} error Why the last connection failed, unless testing.
 * @property {string[]} tools The last connection's, unless testing.
 * @property {boolean} canDelete From a project's scope, only one that isn't
 *   on for every project.
 * @property {boolean} switchOff Whether the switch is disabled.
 * @property {string} switchLabel
 */

/**
 * @param {McpServer} s
 * @param {{ writable: boolean, testing: boolean, here?: Here, t: Translate }} opts
 *   `here`: in a project's scope, the server as that project has it — what
 *   the switch then says and changes.
 * @returns {RowView}
 */
export function rowView(s, { writable, testing, here, t }) {
  const on = here ? here.on && !here.replaced : s.enabled;
  const badges = [s.transport === 'stdio' ? 'stdio' : 'HTTP'];
  // How this scope differs from the other, where it does.
  let note;
  if (here?.replaced) note = t('pmcp.replaced');
  else if (here) note = here.on === here.enabled ? undefined : t(here.on ? 'pmcp.onHere' : 'pmcp.offHere');
  else if (!s.enabled) note = s.projects.length ? t('mcp.onlyIn', { n: s.projects.length }) : t('mcp.off');
  if (note) badges.push(note);
  if (s.spec.defer === true) badges.push(t('mcp.toolsDefer'));
  const status = testing ? null : s.status;
  return {
    on,
    badges,
    target: target(s),
    error: status && !status.ok && status.error ? status.error : null,
    tools: status?.ok ? status.tools : [],
    canDelete: !here?.enabled,
    // A project's switch is kept beside config.json, not in it.
    switchOff: here ? here.replaced : !writable,
    switchLabel: t(here ? 'pmcp.switch' : 'mcp.enabled', { name: s.name }),
  };
}

/** Still to be turned on or off: a server that can't run (`error`) can't be. @param {OwnServer} s */
const undecided = (s) => s.state === 'pending' && !s.error;

/**
 * How many servers the project's .mcp.json names that are still to be
 * turned on or off: the line over the composer (project-mcp.js) says so.
 * @param {Listing | null} listing null: no project to ask about.
 */
export function undecidedCount(listing) {
  return (listing?.servers ?? []).filter(undecided).length;
}

/**
 * What that line says about `n` servers.
 * @param {number} n
 * @param {Translate} t
 */
export function pendingText(n, t) {
  return n === 1 ? t('pmcp.pendingOne') : t('pmcp.pending', { n });
}

/**
 * A server the project's .mcp.json names: what it runs, the entry as
 * written — what turning it on agrees to — and its switch.
 * @param {OwnServer} s
 * @param {boolean} writable Whether config.json is: its guard covers the switch.
 */
export function ownRowView(s, writable) {
  return {
    on: s.state === 'on',
    switchOff: !!s.error || !writable,
    undecided: undecided(s),
    deferred: s.spec.defer === true,
    target: specTarget(s.spec),
    // Under it: why it can't run, else (on) its last connection.
    showStatus: !s.error && s.state === 'on',
    entry: JSON.stringify(s.spec, null, 2),
  };
}

/**
 * A project scope's sections, in order: its own servers (only when it has
 * some, or a broken file), then the added ones as the project has them.
 * @param {Listing} listing
 * @param {McpServer[]} servers
 */
export function projectView(listing, servers) {
  const own = listing.servers.length > 0 || !!listing.error;
  const here = new Map(listing.global.map((g) => [g.name, g]));
  return {
    own,
    // One the listing hasn't caught up with follows its own switch, as the
    // project then has it — still a row of this scope.
    added: servers.map((s) => ({
      server: s,
      here: here.get(s.name) ?? { name: s.name, on: s.enabled, enabled: s.enabled, replaced: false },
    })),
    // Where else a server can come from, for a project that has no file yet.
    footnote: listing.local && !own,
  };
}

/** The editor's start: one saved server (masked), or nothing. @param {McpServer | undefined} stored */
export function editorText(stored) {
  return stored ? JSON.stringify({ mcpServers: { [stored.name]: stored.spec } }, null, 2) : '';
}

/**
 * Whether the saved server an editor opened on is gone from the config —
 * deleted, or renamed, elsewhere: there is nothing left to save over.
 * @param {McpServer | undefined} stored
 * @param {McpServer[]} servers
 */
export function goneElsewhere(stored, servers) {
  return !!stored && !servers.some((s) => s.name === stored.name);
}

/**
 * What a save refused after its editor was left says, as a toast: which
 * servers, and why.
 * @param {string | null} original The saved server the editor edited, if any.
 * @param {any} doc What was sent.
 * @param {string} error
 * @param {Translate} t
 */
export function refusedSave(original, doc, error, t) {
  return t('mcp.saveFailed', { name: original ?? savedNames(doc).join(', '), error });
}

/** The editor's height: grows with the JSON (or the example), within a band. @param {string} text */
export function editorRows(text) {
  return Math.min(22, Math.max(8, (text || EXAMPLE).split('\n').length + 1));
}

/** Whether a saved server has env or header values to show. @param {McpServer | undefined} stored */
export function hasSecrets(stored) {
  return (
    !!stored &&
    ['env', 'headers'].some((k) => {
      const v = stored.spec[k];
      return v && typeof v === 'object' && Object.keys(v).length > 0;
    })
  );
}

/**
 * The editor's hint: the format, then what holds for this form.
 * @param {{ secrets: boolean, project: string | null }} form `project`: the
 *   name of the project a new server is added for.
 * @param {Translate} t
 */
export function editorHint({ secrets, project }, t) {
  const hints = [t('mcp.jsonHint')];
  if (secrets) hints.push(t('mcp.maskHint'));
  if (project !== null) hints.push(t('pmcp.addHint', { name: project }));
  // Sentences run on; a full-width stop needs no space after it.
  return hints.reduce((all, next) => all + (/[。！？]$/.test(all) ? '' : ' ') + next);
}

/**
 * The editor's text as a document, or what is wrong with it. `invalid`: the
 * text is not JSON (an empty editor is not that).
 * @param {string} text
 * @param {Translate} t
 * @returns {{ doc: any } | { problem: string, invalid: boolean }}
 */
export function parseDocument(text, t) {
  const raw = text.trim();
  if (!raw) return { problem: t('mcp.jsonEmpty'), invalid: false };
  try {
    return { doc: JSON.parse(raw) };
  } catch (err) {
    return { problem: t('mcp.jsonInvalid', { error: String(err.message || err) }), invalid: true };
  }
}

/**
 * The controls over the JSON: shown for a document naming one server, the
 * proxy only for a url.
 * @typedef {{ shown: boolean, disabled: boolean, defer: boolean, proxy: 'default' | 'on' | 'off', http: boolean }} OptionsView
 */

/** Before the editor named one server: hidden, and nothing hidden inside. @type {OptionsView} */
export const NO_OPTIONS = { shown: false, disabled: false, defer: false, proxy: 'default', http: true };

/**
 * The options for the editor's text now. While the text doesn't parse they
 * are held as they were, disabled, so the form doesn't jump mid-edit.
 * @param {string} text
 * @param {OptionsView} before
 * @returns {OptionsView}
 */
export function optionsView(text, before) {
  const raw = text.trim();
  let doc;
  try {
    doc = raw ? JSON.parse(raw) : null;
  } catch {
    return { ...before, disabled: true };
  }
  const spec = soleServer(doc);
  if (!spec) return { ...before, shown: false };
  const o = optionsOf(spec);
  return { shown: true, disabled: false, defer: o.defer, proxy: o.proxy, http: o.http };
}

/** The names a saved document gives its servers, as the server read them. @param {any} doc */
export function savedNames(doc) {
  const servers = doc && typeof doc === 'object' ? doc.mcpServers ?? doc : {};
  return Object.keys(servers);
}

/**
 * One line of the editor's test: a server's outcome.
 * @param {McpStatus & { name: string }} r
 * @param {Translate} t
 */
export function resultLine(r, t) {
  const tools = r.tools.slice(0, 8).join(', ') + (r.tools.length > 8 ? ' …' : '');
  return {
    ok: r.ok,
    name: r.name,
    text: r.ok ? t('mcp.resultOk', { n: r.tools.length, tools }) : r.error || t('mcp.statusFail'),
  };
}

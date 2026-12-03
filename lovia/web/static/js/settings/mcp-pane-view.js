// Settings → MCP with Preact: the server list (one scope or the other) and
// the JSON editor that adds or edits servers. The pane follows the config
// (it redraws on every `config-loaded`) and the picked project's listing; an
// editor's text is its own state, so it survives both. What the pane decides
// is mcp-pane.js's.
//
// Late answers, per request: a save always toasts, refreshes and tries the
// servers it saved, and goes back to the list only if its own editor is
// still on screen (refused, it says so there, else in a toast); an editor's
// test or secrets land on that editor only; a switch or delete waits for the
// list's write before it, then draws nothing itself (the config it refreshes
// does); a project's listing is dropped when a newer one was asked for. A
// component that is gone draws nothing: Preact drops a state update for an
// unmounted component.
import { render } from '../../vendor/preact.js';
import { useLayoutEffect, useRef, useState } from '../../vendor/preact-hooks.js';
import { api } from '../core/api.js';
import {
  BackButton,
  Field,
  GhostButton,
  ReadOnlyNotice,
  Segmented,
  cls,
  focusLost,
  message,
} from '../ui/form-view.js';
import { glyph } from '../ui/glyph.js';
import { t } from '../core/i18n.js';
import { swapSecrets, withOption } from './mcp-options.js';
import {
  EXAMPLE,
  NO_OPTIONS,
  editorHint,
  editorRows,
  editorText,
  goneElsewhere,
  hasSecrets,
  optionsView,
  ownRowView,
  parseDocument,
  projectView,
  refusedSave,
  resultLine,
  rowView,
  savedNames,
} from './mcp-pane.js';
import { cfg, loadConfig, nextFieldId } from './model-config.js';
import { html } from '../ui/preact-html.js';
import { store } from '../core/store.js';
import { toast } from '../ui/toast.js';
import { confirmDialog } from '../ui/ui.js';
import { formatDateTime, formatTimeSmart } from '../core/util.js';
import { workspaceName } from '../core/workspaces.js';

/** @typedef {import('./mcp-pane.js').McpServer} McpServer */
/** @typedef {import('./mcp-pane.js').McpStatus} McpStatus */
/** @typedef {import('./mcp-pane.js').Listing} Listing */
/** @typedef {import('./mcp-pane.js').Pick} Pick */
/**
 * An editor: a saved server's (`server`), or a new document's — for one
 * project alone when `project` names it. The list, back `from` an editor:
 * that server's (null: a new one's), whose button gets the focus back.
 * @typedef {{ name: 'list', from?: string | null }
 *   | { name: 'form', server: string | null, project: string | null, key: number }} View
 */

/** @type {View} */
const LIST = { name: 'list' };
let _forms = 0;

// Kept across visits to other tabs, each a new pane: the list's writes, one
// at a time in click order (each rebuilds the agents), and the servers being
// tested, whose rows say so until the answer is in.
let writes = /** @type {Promise<unknown>} */ (Promise.resolve());
/** Each server being tested, and its newest test. */
const testing = /** @type {Map<string, Promise<unknown>>} */ (new Map());
/** The panes on screen, told when `testing` changes. */
const testers = /** @type {Set<(names: Set<string>) => void>} */ (new Set());
const tested = () => testers.forEach((tell) => tell(new Set(testing.keys())));
const ADD = '.lv-cfg-pane-head .lv-btn, .lv-mcp-empty .lv-btn';

// ---- the list ------------------------------------------------------------------

/** The last connection, as a line: dot, outcome, tool count, when. @param {{ status: McpStatus | null }} props */
function StatusLine({ status }) {
  if (!status) {
    return html`
      <div class="lv-mcp-status lv-mcp-status-none">
        <span class="lv-mcp-dot"></span>
        <span>${t('mcp.statusNone')}</span>
      </div>
    `;
  }
  return html`
    <div class=${cls('lv-mcp-status', status.ok ? 'lv-mcp-status-ok' : 'lv-mcp-status-fail')}>
      <span class="lv-mcp-dot"></span>
      <span>${status.ok ? t('mcp.statusOk', { n: status.tools.length }) : t('mcp.statusFail')}</span>
      ${' · '}
      <time class="lv-mcp-when" title=${formatDateTime(status.at, { seconds: true })}>
        ${formatTimeSmart(status.at)}
      </time>
    </div>
  `;
}

function TestingLine() {
  return html`
    <div class="lv-mcp-status lv-mcp-status-testing">
      <span class="lv-mcp-dot"></span>
      <span>${t('mcp.testing')}</span>
    </div>
  `;
}

/**
 * An on/off switch. A flip shows until its write is answered; then the
 * switch says what the config does.
 * @param {{ on: boolean, label: string, title?: string, disabled: boolean,
 *   onFlip: (on: boolean) => Promise<void> }} props
 */
function Switch({ on, label, title = undefined, disabled, onFlip }) {
  const [flipped, setFlipped] = useState(/** @type {boolean | null} */ (null));
  const flips = useRef(0);
  const shown = flipped ?? on;
  const flip = async () => {
    const mine = ++flips.current;
    setFlipped(!shown);
    try {
      await onFlip(!shown);
    } finally {
      if (flips.current === mine) setFlipped(null);
    }
  };
  return html`
    <button
      class="lv-switch"
      type="button"
      role="switch"
      aria-checked=${String(shown)}
      aria-label=${label}
      title=${title}
      disabled=${disabled}
      onClick=${flip}
    >
      <span class="lv-switch-knob"></span>
    </button>
  `;
}

/**
 * `back`: the list is back from a new server's editor, which this opened.
 * @param {{ label: string, primary?: boolean, disabled: boolean, back: boolean, onClick: () => void }} props
 */
function AddButton({ label, primary = false, disabled, back, onClick }) {
  const button = useRef(/** @type {HTMLButtonElement | null} */ (null));
  useLayoutEffect(() => {
    if (back && focusLost()) button.current?.focus();
  }, []);
  return html`
    <button
      ref=${button}
      class=${cls('lv-btn', primary && 'lv-btn-primary', 'lv-btn-sm')}
      type="button"
      disabled=${disabled}
      onClick=${onClick}
    >
      ${`＋ ${label}`}
    </button>
  `;
}

/** The list's head: the page's title, and a button to add a server. @param {{ add?: any }} props */
function ListHead({ add = null }) {
  return html`
    <div class="lv-cfg-pane-head">
      <span class="lv-cfg-pane-title">${t('mcp.title')}</span>
      ${add}
    </div>
  `;
}

/**
 * What a write from the list needs: the pane runs it, one at a time, and
 * says whether it went through.
 * @typedef {object} ListActions
 * @property {(write: () => Promise<unknown>) => Promise<boolean>} act
 * @property {(names: string[]) => void} test
 * @property {(server: string | null) => void} open
 * @property {(source: 'project' | 'global', name: string, on: boolean) => () => Promise<unknown>} setHere
 *   The write, for the project picked now: it may run after another.
 * @property {string | null | undefined} back The view's `from`.
 */

/**
 * One server's row: name and how it connects, its last connection (and the
 * tools it had), then its controls.
 * @param {{ server: McpServer, writable: boolean, testing: boolean,
 *   here?: import('./mcp-pane.js').Here, actions: ListActions }} props
 */
function ServerRow({ server: s, writable, testing, here = undefined, actions }) {
  const row = rowView(s, { writable, testing, here, t });
  // A project's switch is kept beside config.json, but written under its
  // guard (PUT /api/config/project/mcp): a read-only config refuses it too.
  const switchOff = row.switchOff || !writable;
  // An editor opened during this row's own writes (a switch flipped twice
  // queues two) would hold the server as it was, and saving it would undo them.
  const [writing, setWriting] = useState(0);
  /** @param {() => Promise<unknown>} write */
  const own = async (write) => {
    setWriting((n) => n + 1);
    try {
      return await actions.act(write);
    } finally {
      setWriting((n) => n - 1);
    }
  };
  // Focus an action took away (only if it is still lost): Test, disabled
  // while it runs, gets it back as it ends; back from this server's editor,
  // its Edit; a delete passes it to the row that took this one's place,
  // else to Add, once this row is gone.
  const testButton = useRef(/** @type {HTMLButtonElement | null} */ (null));
  const editButton = useRef(/** @type {HTMLButtonElement | null} */ (null));
  const retest = useRef(false);
  useLayoutEffect(() => {
    if (testing || !retest.current) return;
    retest.current = false;
    if (focusLost()) testButton.current?.focus();
  }, [testing]);
  useLayoutEffect(() => {
    if (actions.back === s.name && focusLost()) editButton.current?.focus();
  }, []);
  const deleted = useRef(/** @type {(() => void) | null} */ (null));
  useLayoutEffect(() => () => deleted.current?.(), []);
  const remove = async (/** @type {MouseEvent} */ e) => {
    const node = /** @type {HTMLElement} */ (e.currentTarget).closest('.lv-mcp-row');
    if (!(await confirmDialog(t('mcp.deleteConfirm', { name: s.name })))) return;
    const list = node?.parentElement;
    const at = list && node ? [...list.children].indexOf(node) : 0;
    const pane = node?.closest('.lv-cfg-pane');
    // Called as the row unmounts, while it is still in the page.
    deleted.current = () =>
      queueMicrotask(() => {
        if (!focusLost()) return;
        const next = list?.isConnected ? list.children[Math.min(at, list.children.length - 1)] : null;
        const to = next?.querySelector('button:enabled') ?? pane?.querySelector(ADD);
        /** @type {HTMLElement | null | undefined} */ (to)?.focus();
      });
    if (!(await own(() => api.deleteMcpServer(s.name)))) deleted.current = null;
  };
  const flip = (/** @type {boolean} */ on) =>
    own(here ? actions.setHere('global', s.name, on) : () => api.setMcpServerEnabled(s.name, on));
  return html`
    <div class=${cls('lv-model-row lv-mcp-row', !row.on && 'lv-off')}>
      <div class="lv-model-row-info">
        <div class="lv-model-row-name">
          ${s.name}
          ${row.badges.map(
            (b) => html`<span key=${b} class="lv-badge lv-badge-plain">${b}</span>`,
          )}
        </div>
        <div class="lv-model-row-meta lv-mono lv-mcp-target" title=${row.target}>
          ${row.target}
        </div>
        ${testing ? html`<${TestingLine} />` : html`<${StatusLine} status=${s.status} />`}
        ${row.error && html`<div class="lv-mcp-error">${row.error}</div>`}
        ${row.tools.length > 0 &&
        html`
          <details class="lv-mcp-tools">
            <summary>${t('mcp.showTools')}</summary>
            <div class="lv-mcp-tool-list">
              ${row.tools.map((tool) => html`<code key=${tool} class="lv-mcp-tool">${tool}</code>`)}
            </div>
          </details>
        `}
      </div>
      <div class="lv-model-row-actions">
        <${GhostButton}
          ref=${testButton}
          label=${t('mcp.test')}
          disabled=${testing}
          onClick=${() => {
            retest.current = true;
            actions.test([s.name]);
          }}
        />
        <${GhostButton}
          ref=${editButton}
          label=${t('mcp.edit')}
          disabled=${writing > 0}
          onClick=${() => actions.open(s.name)}
        />
        ${row.canDelete &&
        html`
          <${GhostButton}
            label=${t('cfg.delete')}
            danger=${true}
            disabled=${!writable}
            onClick=${remove}
          />
        `}
      </div>
      <${Switch}
        on=${row.on}
        label=${row.switchLabel}
        title=${t(row.on ? 'mcp.turnOff' : 'mcp.turnOn')}
        disabled=${switchOff}
        onFlip=${flip}
      />
    </div>
  `;
}

/**
 * A server the project's .mcp.json names, with its switch.
 * @param {{ server: import('./mcp-pane.js').OwnServer, writable: boolean, actions: ListActions }} props
 */
function OwnRow({ server: s, writable, actions }) {
  const row = ownRowView(s, writable);
  return html`
    <div class=${cls('lv-model-row lv-mcp-row', !row.on && 'lv-off')}>
      <div class="lv-model-row-info">
        <div class="lv-model-row-name">
          ${s.name}
          ${row.undecided && html`<span class="lv-badge">${t('pmcp.undecided')}</span>`}
          ${row.deferred && html`<span class="lv-badge lv-badge-plain">${t('mcp.toolsDefer')}</span>`}
        </div>
        <div class="lv-model-row-meta lv-mono lv-mcp-target" title=${row.target}>
          ${row.target}
        </div>
        ${s.error && html`<div class="lv-mcp-error">${s.error}</div>`}
        ${row.showStatus && html`<${StatusLine} status=${s.status} />`}
        <details class="lv-mcp-tools">
          <summary>${t('pmcp.entry')}</summary>
          <pre class="lv-mcp-entry">${row.entry}</pre>
        </details>
      </div>
      <${Switch}
        on=${row.on}
        label=${t('pmcp.switch', { name: s.name })}
        disabled=${row.switchOff}
        onFlip=${(/** @type {boolean} */ on) => actions.act(actions.setHere('project', s.name, on))}
      />
    </div>
  `;
}

/**
 * "All projects" ⇄ "One project", and which.
 * @param {{ pick: Pick, projects: { root: string | undefined }[], onPick: (next: Pick) => void }} props
 */
function ScopeRow({ pick, projects, onPick }) {
  return html`
    <div class="lv-scope-row">
      <${Segmented}
        label=${t('pmcp.scope')}
        options=${[
          ['global', t('pmcp.all')],
          ['project', t('pmcp.one')],
        ]}
        value=${pick.layer}
        onPick=${(/** @type {string} */ v) => onPick({ ...pick, layer: /** @type {Pick['layer']} */ (v) })}
      />
      ${pick.layer === 'project' &&
      projects.length > 1 &&
      html`
        <select
          class="lv-dialog-input lv-settings-select"
          aria-label=${t('pmcp.project')}
          value=${pick.root ?? ''}
          onChange=${(/** @type {any} */ e) => onPick({ ...pick, root: e.currentTarget.value || undefined })}
        >
          ${projects.map(
            (p) => html`<option key=${p.root ?? ''} value=${p.root ?? ''}>${workspaceName(p.root)}</option>`,
          )}
        </select>
      `}
    </div>
  `;
}

/**
 * One project's scope: the servers its own .mcp.json names, each to
 * confirm, then the added ones as the project has them.
 * @param {{ config: any, listing: Listing | null, name: string, testing: Set<string>,
 *   actions: ListActions }} props
 */
function ProjectList({ config, listing, name, testing, actions }) {
  if (!listing) {
    return html`
      <${ListHead} />
      <div class="lv-cfg-hint">…</div>
    `;
  }
  if (!listing.project) {
    return html`
      <${ListHead} />
      <div class="lv-cfg-hint lv-mcp-intro">${t('pmcp.noProject')}</div>
    `;
  }
  const view = projectView(listing, config.mcp.servers);
  const add = html`
    <${AddButton}
      label=${t('pmcp.add')}
      disabled=${!config.writable}
      back=${actions.back === null}
      onClick=${() => actions.open(null)}
    />
  `;
  return html`
    <${ListHead} add=${add} />
    <div class="lv-cfg-hint lv-mcp-intro">${t('pmcp.intro', { name })}</div>
    ${view.own &&
    html`
      <div class="lv-mcp-heading">${t('pmcp.own')}</div>
      <div class="lv-cfg-hint lv-mcp-intro">${t('pmcp.ownIntro')}</div>
      ${listing.servers.length > 0 &&
      html`
        <div class="lv-model-list">
          ${listing.servers.map(
            (s) => html`
              <${OwnRow}
                key=${s.name}
                server=${s}
                writable=${config.writable}
                actions=${actions}
              />
            `,
          )}
        </div>
      `}
      ${listing.error && html`<div class="lv-mcp-error">${listing.error}</div>`}
      <div class="lv-mcp-heading">${t('pmcp.global')}</div>
    `}
    ${view.added.length
      ? html`
          <div class="lv-model-list">
            ${view.added.map(
              ({ server, here }) => html`
                <${ServerRow}
                  key=${server.name}
                  server=${server}
                  writable=${config.writable}
                  testing=${testing.has(server.name)}
                  here=${here}
                  actions=${actions}
                />
              `,
            )}
          </div>
        `
      : html`<div class="lv-cfg-hint">${t('pmcp.empty')}</div>`}
    ${view.footnote && html`<div class="lv-cfg-footnote">${t('pmcp.fileHint')}</div>`}
  `;
}

/**
 * Every project's servers.
 * @param {{ config: any, testing: Set<string>, actions: ListActions }} props
 */
function GlobalList({ config, testing, actions }) {
  /** @type {McpServer[]} */
  const servers = config.mcp.servers;
  const add = (/** @type {boolean} */ primary) => html`
    <${AddButton}
      label=${t('mcp.add')}
      primary=${primary}
      disabled=${!config.writable}
      back=${actions.back === null}
      onClick=${() => actions.open(null)}
    />
  `;
  return html`
    <${ListHead} add=${servers.length > 0 && add(false)} />
    <div class="lv-cfg-hint lv-mcp-intro">${t('mcp.intro')}</div>
    ${servers.length
      ? html`
          <div class="lv-model-list">
            ${servers.map(
              (s) => html`
                <${ServerRow}
                  key=${s.name}
                  server=${s}
                  writable=${config.writable}
                  testing=${testing.has(s.name)}
                  actions=${actions}
                />
              `,
            )}
          </div>
        `
      : html`
          <div class="lv-mcp-empty">
            <div class="lv-cfg-hint">${t('mcp.empty')}</div>
            ${add(true)}
          </div>
        `}
  `;
}

// ---- the editor ----------------------------------------------------------------

/**
 * Show / hide a saved server's env and header values in the editor. They
 * arrive masked; the stored ones are asked for on the first show, and only
 * values still as they were swap — one typed over stays as typed.
 * @param {{ stored: McpServer, area: import('../../vendor/preact-hooks.js').Ref<HTMLTextAreaElement | null>,
 *   onText: (text: string) => void }} props
 */
function RevealButton({ stored, area, onText }) {
  const [shown, setShown] = useState(false);
  // Read and written across the secrets' request: a click is never stale.
  const now = useRef(false);
  const real = useRef(/** @type {import('./mcp-options.js').Secrets | null} */ (null));
  const click = async () => {
    const masked = /** @type {import('./mcp-options.js').Secrets} */ ({
      env: stored.spec.env,
      headers: stored.spec.headers,
    });
    try {
      real.current ??= await api.getMcpSecrets(stored.name);
    } catch (err) {
      toast(message(err), { type: 'error' });
      return;
    }
    const node = area.current;
    if (!node) return;
    const text = now.current
      ? swapSecrets(node.value, real.current, masked)
      : swapSecrets(node.value, masked, real.current);
    if (text === null) {
      toast(t('mcp.revealNeedsJson'), { type: 'error' });
      return;
    }
    now.current = !now.current;
    onText(text);
    setShown(now.current);
  };
  return html`
    <button
      class="lv-btn lv-btn-ghost lv-btn-sm lv-mcp-reveal"
      type="button"
      aria-pressed=${String(shown)}
      onClick=${click}
    >
      ${glyph(shown ? 'eye-off' : 'eye', 14)}
      ${t(shown ? 'mcp.hideSecrets' : 'mcp.showSecrets')}
    </button>
  `;
}

/**
 * The editor's lovia-only options, for a document naming one server: how
 * its tools reach the model (`defer`) and, for a url, the proxy
 * (`trustEnv`). Controls over the JSON, which stays the truth.
 * @param {{ options: import('./mcp-pane.js').OptionsView,
 *   onSet: (option: 'defer' | 'proxy', value: boolean | 'default' | 'on' | 'off') => void }} props
 */
function Options({ options, onSet }) {
  return html`
    <div class="lv-mcp-options" hidden=${!options.shown}>
      <${Field} label=${t('mcp.tools')} hint=${t('mcp.toolsHint')}>
        <${Segmented}
          label=${t('mcp.tools')}
          options=${[
            ['all', t('mcp.toolsAll')],
            ['defer', t('mcp.toolsDefer')],
          ]}
          value=${options.defer ? 'defer' : 'all'}
          disabled=${options.disabled}
          onPick=${(/** @type {string} */ v) => onSet('defer', v === 'defer')}
        />
      <//>
      <${Field} label=${t('cfg.proxy')} hint=${t('cfg.proxyHint')} hidden=${!options.http}>
        <${Segmented}
          label=${t('cfg.proxy')}
          options=${[
            ['default', t('cfg.proxyDefault')],
            ['off', t('cfg.proxyOff')],
            ['on', t('cfg.proxyOn')],
          ]}
          value=${options.proxy}
          disabled=${options.disabled}
          onPick=${(/** @type {string} */ v) => onSet('proxy', /** @type {'default' | 'on' | 'off'} */ (v))}
        />
      <//>
    </div>
  `;
}

/**
 * The JSON editor: a new document, or one saved server (masked). The saved
 * server is read once, as the editor opens.
 * @param {{ config: any, view: Extract<View, { name: 'form' }>, projectName: string,
 *   onBack: () => void, onSaved: (names: string[]) => void, loadListing: () => Promise<void> }} props
 */
function McpForm({ config, view, projectName, onBack, onSaved, loadListing }) {
  /** @type {[McpServer | undefined, any]} */
  const [stored] = useState(() =>
    view.server ? config.mcp.servers.find((/** @type {McpServer} */ s) => s.name === view.server) : undefined,
  );
  const [text, setText] = useState(() => editorText(stored));
  const [options, setOptions] = useState(() => optionsView(editorText(stored), NO_OPTIONS));
  // Hidden, a message keeps its text (as it always has).
  const [syntax, setSyntax] = useState({ text: '', shown: false, invalid: false });
  const [error, setError] = useState({ text: '', shown: false });
  /** results: null before a test, 'asking' while one runs. */
  const [probe, setProbe] = useState({
    busy: false,
    results: /** @type {null | 'asking' | ReturnType<typeof resultLine>[]} */ (null),
  });
  const [saving, setSaving] = useState(false);
  const saveBusy = useRef(false); // one save at a time, whatever was drawn yet
  const [id] = useState(nextFieldId);
  const [hint] = useState(() => editorHint({ secrets: hasSecrets(stored), project: view.project && projectName }, t));
  const area = useRef(/** @type {HTMLTextAreaElement | null} */ (null));
  // Left (Back, another tab, Settings closed): a save refused then says so in a toast.
  const shown = useRef(true);
  useLayoutEffect(() => {
    area.current?.focus();
    return () => {
      shown.current = false;
    };
  }, []);
  // Not while saving: a save that renames the server is not a delete.
  const gone = !saving && goneElsewhere(stored, config.mcp.servers);

  /** @param {string} next */
  const edit = (next) => {
    setText(next);
    setOptions((o) => optionsView(next, o));
  };
  /** The editor's text as the page shows it, which is what Test and Save send. */
  const onScreen = () => {
    const now = area.current ? area.current.value : text;
    if (now !== text) edit(now);
    return now;
  };
  /** The text's document, or null (said under it) when it isn't one. @param {string} value */
  const check = (value) => {
    const out = parseDocument(value, t);
    if ('doc' in out) {
      setSyntax((s) => ({ ...s, shown: false, invalid: false }));
      return out.doc;
    }
    setSyntax((s) => ({ text: out.problem, shown: true, invalid: out.invalid || s.invalid }));
    setError((e) => ({ ...e, shown: false })); // one message at a time
    return null;
  };
  const onInput = (/** @type {any} */ e) => {
    const value = e.currentTarget.value;
    edit(value);
    // Quiet while typing; say what's wrong again only once it was said.
    if (syntax.shown) check(value);
  };
  /** @param {'defer' | 'proxy'} option @param {boolean | 'default' | 'on' | 'off'} value */
  const setOption = (option, value) => {
    const next = withOption(onScreen(), option, value);
    if (next !== null) edit(next);
  };

  const test = async () => {
    const doc = check(onScreen());
    if (doc === null) return;
    setError((e) => ({ ...e, shown: false }));
    setProbe({ busy: true, results: 'asking' });
    try {
      const out = await api.testMcpServers({ document: doc, original: stored?.name ?? null });
      setProbe({ busy: false, results: out.results.map((/** @type {any} */ r) => resultLine(r, t)) });
    } catch (err) {
      setProbe({ busy: false, results: null });
      setError({ text: message(err), shown: true });
    }
  };

  const save = async () => {
    const doc = check(onScreen());
    if (doc === null || saveBusy.current || !config.writable || gone) return;
    saveBusy.current = true;
    setSaving(true);
    setError((e) => ({ ...e, shown: false }));
    try {
      if (stored) await api.updateMcpServer(stored.name, doc);
      else await api.addMcpServers(doc, view.project ?? undefined);
    } catch (err) {
      if (shown.current) setError({ text: message(err), shown: true });
      else toast(refusedSave(stored?.name ?? null, doc, message(err), t), { type: 'error' });
      saveBusy.current = false;
      setSaving(false);
      return;
    }
    // Saved, whatever the reads after it say: those fail on their own.
    await Promise.all([loadConfig(), loadListing()]).catch((err) => toast(message(err), { type: 'error' }));
    toast(t('cfg.saved'));
    onSaved(savedNames(doc));
  };
  const onKey = (/** @type {KeyboardEvent} */ e) => {
    // ⌘/Ctrl+Enter saves from the editor, as in the composer.
    if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) {
      e.preventDefault();
      save();
    }
  };

  const title = stored
    ? html`
        ${`${t('mcp.edit')} `}
        <span class="lv-mcp-title-name">${stored.name}</span>
      `
    : t(view.project ? 'pmcp.add' : 'mcp.newTitle');
  const reveal =
    stored && hasSecrets(stored)
      ? html`<${RevealButton} stored=${stored} area=${area} onText=${edit} />`
      : undefined;
  return html`
    <div>
      <div class="lv-cfg-form-head">
        <${BackButton} onClick=${onBack} />
        <span class="lv-cfg-pane-title">${title}</span>
      </div>
      ${gone &&
      html`
        <div class="lv-cfg-notice" role="note">
          ${t('mcp.gone', { name: stored?.name })}
        </div>
      `}
      <div class="lv-cfg-form lv-mcp-form">
        <${Field} label=${t('mcp.json')} id=${id} hint=${hint} aside=${reveal}>
          <textarea
            ref=${area}
            class=${cls('lv-dialog-input lv-cfg-input lv-mono lv-mcp-json', syntax.invalid && 'lv-invalid')}
            spellcheck=${false}
            wrap="off"
            autocapitalize="off"
            placeholder=${EXAMPLE}
            rows=${editorRows(text)}
            id=${id}
            value=${text}
            onInput=${onInput}
            onKeyDown=${onKey}
          ></textarea>
        <//>
        <div class="lv-cfg-error lv-mcp-syntax" hidden=${!syntax.shown}>
          ${syntax.text}
        </div>
        <${Options} options=${options} onSet=${setOption} />
        <div class="lv-mcp-results" aria-live="polite">
          ${probe.results === 'asking'
            ? html`<div class="lv-cfg-hint">${t('mcp.testingHint', { s: config.mcp.timeout })}</div>`
            : (probe.results || []).map(
                (r, i) => html`
                  <div key=${i} class=${cls('lv-mcp-result', r.ok ? 'lv-mcp-status-ok' : 'lv-mcp-status-fail')}>
                    <span class="lv-mcp-dot"></span>
                    <strong>${r.name}</strong>
                    ${` ${r.text}`}
                  </div>
                `,
              )}
        </div>
      </div>
      <div class="lv-cfg-error" hidden=${!error.shown}>
        ${error.text}
      </div>
      <div class="lv-cfg-form-actions">
        <div class="lv-cfg-test-row">
          <button
            class="lv-btn lv-cfg-test-btn"
            type="button"
            disabled=${probe.busy}
            onClick=${test}
          >
            ${t(probe.busy ? 'mcp.testing' : 'mcp.test')}
          </button>
        </div>
        <div class="lv-cfg-form-end">
          <${GhostButton} label=${t('cfg.cancel')} onClick=${onBack} />
          <button
            class="lv-btn lv-btn-primary"
            type="button"
            disabled=${saving || !config.writable || gone}
            onClick=${save}
          >
            ${t('cfg.save')}
          </button>
        </div>
      </div>
    </div>
  `;
}

// ---- the pane --------------------------------------------------------------------

/**
 * The list ⇄ an editor, over the config and the picked project's listing as
 * they are now.
 * @param {{ shared: Pick, projects: { root: string | undefined }[] }} props `shared`:
 *   the scope, kept across visits to other tabs.
 */
function McpPane({ shared, projects }) {
  const [config, setConfig] = useState(cfg);
  const [failed, setFailed] = useState(/** @type {string | null} */ (null));
  const [pick, setPick] = useState(() => ({ ...shared }));
  const pickNow = useRef(pick);
  /** The picked project's servers; null in the global scope, or until read. */
  const [listing, setListing] = useState(/** @type {Listing | null} */ (null));
  const asked = useRef(0); // bumped per read: a slower, older answer is dropped
  const [view, setView] = useState(/** @type {View} */ (LIST));
  const shown = useRef(view);
  shown.current = view;
  const [testingNow, setTestingNow] = useState(() => new Set(testing.keys()));

  const newest = useRef(/** @type {Promise<void>} */ (Promise.resolve()));
  /**
   * Read the picked project's servers; nothing to read in the global scope.
   * Settles once the newest read asked for is drawn: a read overtaken by a
   * newer one is dropped and waits for that one.
   */
  const loadListing = () => {
    const mine = ++asked.current;
    const load = (async () => {
      const { layer, root } = pickNow.current;
      if (layer !== 'project') {
        setListing(null);
        return;
      }
      const read = await api.getProjectMcp(root ? { root } : {});
      if (mine === asked.current) setListing(read);
      else await newest.current;
    })();
    newest.current = load;
    return load;
  };

  useLayoutEffect(() => {
    const off = store.on('config-loaded', () => {
      if (pickNow.current.layer !== 'project') {
        setConfig(cfg());
        return;
      }
      // A project's rows say what its listing says of the config's servers:
      // the config is drawn with a listing read after it.
      loadListing()
        .catch(() => {})
        .then(() => setConfig(cfg()));
    });
    setConfig(cfg()); // what loaded before the listener did
    testers.add(setTestingNow);
    setTestingNow(new Set(testing.keys()));
    // Runs record each server's connection as they start, so what this page
    // cached may be behind: shown now, then what the server says — with the
    // picked project's servers, which are read every time.
    if (cfg()) loadConfig().catch(() => {});
    else loadConfig().catch((err) => setFailed(message(err)));
    loadListing().catch(() => {});
    return () => {
      off();
      testers.delete(setTestingNow);
    };
  }, []);

  /**
   * Test saved servers — each on its own, at once — and show each outcome as
   * it lands. Also run right after a save, so the list never says "not
   * connected yet" about a server just tried in the editor.
   * @param {string[]} names
   */
  const testSaved = (names) => {
    for (const name of names) {
      // One test of a server at a time: one asked during another (after a
      // save, say) runs once that one ends, which then draws nothing.
      const run = (testing.get(name) ?? Promise.resolve()).then(() =>
        api.testMcpServers({ name }).catch((err) => toast(message(err), { type: 'error' })),
      );
      testing.set(name, run);
      run.then(async () => {
        if (testing.get(name) !== run) return;
        testing.delete(name);
        await loadConfig().catch(() => {}); // else the next redraw shows what there is
        tested();
      });
    }
    tested();
  };

  /** @type {ListActions} */
  const actions = {
    // A failure is a toast: the redraw would wipe anything said in place.
    // A write clicked while another runs waits for it, its switch flipped.
    async act(write) {
      const turn = writes.then(async () => {
        try {
          await write();
          await Promise.all([loadConfig(), loadListing()]);
          return true;
        } catch (err) {
          toast(message(err), { type: 'error' });
          return false;
        }
      });
      writes = turn;
      const ok = await turn;
      // The line over the composer counts what a project still has to confirm.
      store.emit('project-mcp-changed');
      return ok;
    },
    test: testSaved,
    open(server) {
      // A new server in a project's scope is for that project alone.
      const project = !server && pickNow.current.layer === 'project' ? listing?.project ?? null : null;
      setView({ name: 'form', server, project, key: ++_forms });
    },
    setHere(source, name, on) {
      const { root } = pickNow.current;
      return () => api.setProjectMcp({ ...(root ? { root } : {}), source, name, on });
    },
    back: view.name === 'list' ? view.from : undefined,
  };

  /** Another scope: its servers, on the list. @param {Pick} next */
  const rescope = (next) => {
    Object.assign(shared, next);
    pickNow.current = next;
    setPick(next);
    setListing(null);
    setView(LIST);
    loadListing().catch((err) => toast(message(err), { type: 'error' }));
  };

  if (!config && failed) return html`<div class="lv-cfg-error">${failed}</div>`;
  if (!config) return html`<div class="lv-cfg-hint">…</div>`;
  const projectName = workspaceName(listing?.project ?? pick.root);
  if (view.name === 'form') {
    return html`
      <${ReadOnlyNotice} config=${config} />
      <${McpForm}
        key=${view.key}
        config=${config}
        view=${view}
        projectName=${projectName}
        onBack=${() => setView({ name: 'list', from: view.server })}
        onSaved=${(/** @type {string[]} */ names) => {
          const now = shown.current;
          // Back on the list, the saved server's Edit takes the focus if it was lost.
          if (now.name === 'form' && now.key === view.key) {
            setView({ name: 'list', from: names[0] ?? null });
          }
          testSaved(names);
        }}
        loadListing=${loadListing}
      />
    `;
  }
  return html`
    <${ReadOnlyNotice} config=${config} />
    <div>
      ${projects.length > 0 && html`<${ScopeRow} pick=${pick} projects=${projects} onPick=${rescope} />`}
      ${pick.layer === 'project'
        ? html`
            <${ProjectList}
              config=${config}
              listing=${listing}
              name=${projectName}
              testing=${testingNow}
              actions=${actions}
            />
          `
        : html`<${GlobalList} config=${config} testing=${testingNow} actions=${actions} />`}
    </div>
  `;
}

/**
 * The Settings → MCP pane, mounted in an element of its own (Preact's render
 * takes over all of a container's children). Settings calls `dispose` when
 * the tab goes.
 * @param {Pick} shared The scope, kept across visits to other tabs.
 * @param {{ root: string | undefined }[]} projects Empty: no project scope.
 * @returns {{ node: HTMLElement, dispose: () => void }}
 */
export function buildMcpPane(shared, projects) {
  const node = document.createElement('div');
  node.className = 'lv-cfg-pane';
  render(html`<${McpPane} shared=${shared} projects=${projects} />`, node);
  return { node, dispose: () => render(null, node) };
}

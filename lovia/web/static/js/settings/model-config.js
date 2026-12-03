// model-config.js — the Settings "Search"/"Skills"/"About" panes (Models is
// models-pane-view.js), the imperative form helpers the other Settings panes
// share (the Preact ones are form-view.js's), the
// composer model chip, and the first-run setup hero. All of it exists only when
// /api/info reports features.settings (the CLI's default agent); embedder
// servers render none of this.
//
// Data flow: GET /api/config is cached on store.modelConfig (keys arrive
// masked — this file never holds a secret). Every write goes through
// api.* → the server validates, persists and hot-swaps the served agent →
// a config_changed event lands on /api/events → _onConfigChanged refreshes
// the cache, the chip and the agent list in every open tab.
import { api } from '../core/api.js';
import { store } from '../core/store.js';
import { t } from '../core/i18n.js';
import { toast } from '../ui/toast.js';
import { segmented } from '../ui/ui.js';
import { icon } from '../ui/icons.js';
import { drawModelChip } from '../chat/model-chip-view.js';
import {
  activeProfile,
  chipFace,
  followSession,
  menuRows,
  ownProfile,
  pickError,
  pickedModel,
  pickValue,
  profileName,
} from '../chat/model-pick.js';

// Refreshes are numbered as asked; `_configShown` is the one in the cache.
let _configAsked = 0;
let _configShown = 0;
/**
 * A chat's picks still on their way: the last one's value and its answer.
 * @type {Map<string, { value: string | null, sent: Promise<any> }>}
 */
const _picks = new Map();
/** Runs started on this page so far: which reply a pick was made during. */
let _runsStarted = 0;

/**
 * Fetch (or refresh) the masked config document into store.modelConfig.
 * Overlapping refreshes apply in the order asked, never backwards: an
 * answer older than the one in the cache is dropped, as it would put back
 * the config from before a change. Each caller gets what the cache holds.
 */
export async function loadConfig() {
  const mine = ++_configAsked;
  const doc = await api.getConfig();
  if (mine > _configShown) {
    _configShown = mine;
    store.modelConfig = doc;
    drawChip();
    store.emit('config-loaded', doc);
  }
  return store.modelConfig;
}

export function cfg() {
  return store.modelConfig;
}

// ---- the chat's own model -------------------------------------------------
// A chat may run on a model other than the default: picked on the chip for a
// new chat (it goes out with the first message), switched there for an open
// one (a PATCH; the next run is on it). A message sent while that PATCH is on
// its way names the pick, so it runs on it all the same. null: the
// default, whatever it is then — so a chat that never picked one follows a
// change of default.

/**
 * Written only by setPick. Starts as an open chat on the default, as the
 * page is before the first chat is known.
 * @type {import('../chat/model-pick.js').PickState}
 */
let _pick = { modelOf: null, draft: null, chat: null };

/** The id the composer's chat picked, if it is still a configured model. */
const picked = () => pickedModel(cfg(), store.sessionId, _pick.draft, _pick.chat);

/** The model the composer's chat runs on: its own pick, else the default. */
const profile = () => activeProfile(cfg(), picked());

/**
 * The one way to change the chat's model: apply it, redraw the chip, then
 * tell the composer (context ring, attach) if the picked model changed.
 * @param {import('../chat/model-pick.js').PickState} next
 */
function setPick(next) {
  const before = picked();
  _pick = next;
  drawChip();
  if (picked() !== before) store.emit('chat-model-changed');
}

/** The open chat changed, or what is known of it did. */
function followChat(/** @type {string | null} */ id, /** @type {any} */ row) {
  // A pick still on its way is newer than what the server said.
  const pending = id ? _picks.get(id) : undefined;
  setPick(followSession(_pick, id, pending ? { model: pending.value } : row, store.streaming));
}

/**
 * The model a message asks its run to be on; undefined: the chat's saved one.
 * A new chat's pick, or an open chat's while this tab's save of it is still
 * on its way — never a pick another tab may have changed since. Read by the
 * composer's send as it builds the request.
 */
export function sendModel() {
  const chat = store.sessionId;
  return chat ? _picks.get(chat)?.value : picked() ?? undefined;
}

/**
 * The composer's chat's own model, when it picked one that isn't the
 * default — its name and context window, for the context ring; else null
 * (the agent's own apply).
 * @returns {{ model: string, window: number | null } | null}
 */
export function chatModelInfo() {
  const p = ownProfile(cfg(), picked(), profile());
  return p ? { model: p.model, window: p.window ?? null } : null;
}

/**
 * Whether the model the chat picked for itself sees images; null when it
 * runs on the default (or the server has no model settings) — the agent's
 * own `vision` answers then. Read by the composer's attach.
 * @returns {boolean | null}
 */
export function chatModelSeesImages() {
  const p = ownProfile(cfg(), picked(), profile());
  return p ? !!p.sees_images : null;
}

// ---- small DOM helpers ----------------------------------------------------

export function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

/** A plain note above a settings form. */
export function notice(text) {
  const box = el('div', 'lv-cfg-notice', text);
  box.setAttribute('role', 'note');
  return box;
}

/**
 * The "config.json isn't writable" note, or null when it is. The server
 * refuses every write then (409 config_read_only); this says so up front,
 * before someone fills in a form that can't be saved.
 */
export function readOnlyNotice() {
  const c = cfg();
  return c && c.writable === false ? notice(t('cfg.readOnly', { file: c.scope.label })) : null;
}

let _fieldIds = 0;

/** A form control's id, unique on the page, for its label to name it. */
export const nextFieldId = () => `cfg-field-${++_fieldIds}`;

export function field(labelText, control, hintText) {
  const wrap = el('div', 'lv-cfg-field');
  const label = /** @type {HTMLLabelElement} */ (el('label', 'lv-cfg-label', labelText));
  // Name a lone form control by its label (screen readers, and a click on
  // the label focuses it); composite controls keep their own naming.
  if (control.matches('input, textarea, select')) {
    if (!control.id) control.id = nextFieldId();
    label.htmlFor = control.id;
  }
  // A <label> names one control; a radio group takes its name as aria-label.
  if (control.getAttribute('role') === 'radiogroup') control.setAttribute('aria-label', labelText);
  wrap.append(label, control);
  if (hintText) wrap.appendChild(el('div', 'lv-cfg-hint', hintText));
  return wrap;
}

export function input(value, { mono = false, placeholder = '', type = 'text' } = {}) {
  const node = /** @type {HTMLInputElement} */ (el('input', 'lv-dialog-input lv-cfg-input'));
  node.type = type;
  node.value = value ?? '';
  node.placeholder = placeholder;
  if (mono) node.classList.add('lv-mono');
  return node;
}

export function ghostBtn(label, onClick) {
  const btn = el('button', 'lv-btn lv-btn-ghost lv-btn-sm', label);
  btn.setAttribute('type', 'button');
  btn.addEventListener('click', onClick);
  return btn;
}

/**
 * A folded section of a form: a chevron row naming it, and — while folded —
 * what is set inside, so nothing set hides behind it. Starts folded.
 * @param {string} title
 */
export function fold(title) {
  const node = /** @type {HTMLDetailsElement} */ (el('details', 'lv-cfg-advanced'));
  const summary = el('summary');
  summary.innerHTML = icon('chevron-right', { size: 14 });
  const said = el('span', 'lv-cfg-advanced-set');
  summary.append(el('span', 'lv-cfg-advanced-title', title), said);
  const body = el('div', 'lv-cfg-advanced-body');
  node.append(summary, body);
  return { node, body, say: (/** @type {string} */ text) => void (said.textContent = text) };
}

/** A form foot's right end: its Cancel and Save (a test sits on the left). */
export function formEnd(...buttons) {
  const end = el('div', 'lv-cfg-form-end');
  end.append(...buttons);
  return end;
}

// ---- Search pane ----------------------------------------------------------

// The hosted search services (lovia/web/search.py), in the order "auto"
// asks them — the strip's order too.
/** @type {[string, string][]} */
const SEARCH_SERVICES = [
  ['parallel', 'Parallel'],
  ['exa', 'Exa'],
  ['tavily', 'Tavily'],
];

/**
 * Settings → Web search: which service `web_search` asks — "auto", one of
 * them, or none — and, folded away, a service's optional key and the proxy
 * route. A choice is saved as it is made and tested at once (a connection,
 * no search spent); a key is saved with its own button.
 */
export function buildSearchPane() {
  const pane = el('div', 'lv-cfg-pane');

  const draw = async () => {
    if (!cfg()) {
      try {
        await loadConfig();
      } catch (err) {
        pane.replaceChildren(el('div', 'lv-cfg-error', String(err.message || err)));
        return;
      }
    }
    const saved = () => cfg().search;
    pane.replaceChildren();
    pane.appendChild(el('div', 'lv-cfg-pane-title', t('cfg.searchTitle')));
    const ro = readOnlyNotice();
    if (ro) pane.appendChild(ro);
    const form = el('div', 'lv-cfg-form');

    /** @type {string} */
    let provider = saved().provider;
    /** The picked service's saved key: { set, hint }, or none. */
    const savedKey = () => saved().keys[provider] || { set: false, hint: null };
    const single = () => SEARCH_SERVICES.some(([id]) => id === provider);

    // One save at a time, in the order made; a failed one says why and puts
    // the pane back as saved.
    let queue = Promise.resolve();
    /** @param {{ provider?: string, trust_env?: boolean | null, api_key?: string }} body */
    const apply = (body) => {
      queue = queue.then(async () => {
        try {
          await api.setSearch(body);
          await loadConfig();
          sayAdvanced();
          void test();
        } catch (err) {
          toast(String(err.message || err), { type: 'error' });
          await loadConfig().catch(() => {});
          void draw();
        }
      });
      return queue;
    };

    const desc = el('div', 'lv-cfg-hint lv-search-desc');
    // The status line, and under it (not in its row) why a service failed.
    const status = el('div');
    /** @param {string} state @param {string} label */
    const statusLine = (state, label) => {
      const line = el('div', `lv-mcp-status lv-mcp-status-${state}`);
      line.append(el('span', 'lv-mcp-dot'), el('span', '', label));
      return line;
    };
    const describeService = () => {
      const name = SEARCH_SERVICES.find(([id]) => id === provider)?.[1];
      if (provider === 'auto') desc.textContent = t('search.about.auto');
      else if (name) desc.textContent = t(`search.about.${provider}`) + t('search.sentTo', { name });
      else desc.textContent = t('search.offHint');
      adv.node.hidden = provider === 'off';
      keyField.hidden = !single();
      sayAdvanced();
    };
    // Folded, the row says what is set: a saved key, a proxy of its own.
    const sayAdvanced = () => {
      const set = [];
      if (single() && savedKey().set) set.push(t('search.keySaved'));
      const own = saved().trust_env ?? null;
      if (own !== null) set.push(t(own ? 'cfg.proxyOn' : 'cfg.proxyOff'));
      adv.say(set.join(' · ') || t('cfg.advancedNone'));
    };

    let tested = 0; // a slower, older answer is dropped
    async function test() {
      const mine = ++tested;
      status.hidden = provider === 'off';
      if (status.hidden) return;
      status.replaceChildren(statusLine('testing', t('mcp.testing')));
      /** @type {{ ok: boolean, service?: string | null, skipped?: { service: string, error: string }[] }} */
      let res;
      try {
        res = await api.testSearch({});
      } catch (err) {
        res = { ok: false, skipped: [{ service: '', error: String(err.message || err) }] };
      }
      if (mine !== tested) return;
      const label = !res.ok
        ? t('search.fail')
        : provider === 'auto' && res.service
          ? t('search.okVia', { name: res.service })
          : t('search.ok');
      status.replaceChildren(statusLine(res.ok ? 'ok' : 'fail', label));
      for (const s of res.skipped || []) {
        // Under "auto", one before the one that answers: why it was passed over.
        const line = el('div', `lv-mcp-error${res.ok ? ' lv-mcp-error-muted' : ''}`);
        line.textContent = provider === 'auto' && s.service ? `${s.service}: ${s.error}` : s.error;
        status.appendChild(line);
      }
    }

    const strip = segmented(
      [['auto', t('search.auto')], ...SEARCH_SERVICES, ['off', t('search.off')]],
      provider,
      (val) => {
        provider = val;
        // A key half typed was the last service's: never this one's.
        editing = false;
        keyIn.value = '';
        renderKey();
        describeService();
        void apply({ provider: val });
      },
    );
    strip.setAttribute('aria-label', t('cfg.searchTitle'));
    form.append(strip, desc, status);

    // Advanced: only what a failure would send you looking for.
    const adv = fold(t('cfg.advanced'));

    /** Typing a key replaces the saved one; Save (or Enter) saves it. */
    let editing = false;
    const keyIn = input('', { type: 'password', placeholder: t('search.keyNone') });
    const saveKey = async () => {
      const key = keyIn.value.trim();
      if (!key) return;
      await apply({ provider, api_key: key });
      editing = false;
      keyIn.value = '';
      renderKey();
    };
    keyIn.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') void saveKey();
    });
    const keyBox = el('div', 'lv-cfg-key');
    const renderKey = () => {
      keyBox.replaceChildren();
      const key = savedKey();
      if (key.set && !editing) {
        const row = el('div', 'lv-cfg-key-set');
        row.appendChild(el('span', 'lv-cfg-key-dot'));
        row.appendChild(el('span', 'lv-cfg-key-mask', t('cfg.apiKeySet', { hint: key.hint || '' })));
        row.appendChild(
          ghostBtn(t('cfg.replace'), () => {
            editing = true;
            renderKey();
            keyIn.focus();
          }),
        );
        row.appendChild(
          ghostBtn(t('cfg.clear'), async () => {
            await apply({ provider, api_key: '' }); // keyless now: the test says whether it answers
            renderKey();
          }),
        );
        keyBox.appendChild(row);
        return;
      }
      const row = el('div', 'lv-cfg-key-edit');
      row.append(keyIn, ghostBtn(t('cfg.save'), () => void saveKey()));
      keyBox.appendChild(row);
      if (key.set) {
        row.appendChild(
          ghostBtn(t('cfg.keep'), () => {
            editing = false;
            keyIn.value = '';
            renderKey();
          }),
        );
      }
    };
    renderKey();
    const keyField = field(t('search.key'), keyBox, t('search.keyHint'));
    adv.body.appendChild(keyField);
    // Through the system proxy or not; null follows Settings → General.
    const trustEnv = saved().trust_env ?? null;
    adv.body.appendChild(
      field(
        t('cfg.proxy'),
        segmented(
          [
            ['default', t('cfg.proxyDefault')],
            ['off', t('cfg.proxyOff')],
            ['on', t('cfg.proxyOn')],
          ],
          trustEnv === null ? 'default' : trustEnv ? 'on' : 'off',
          (val) => void apply({ trust_env: val === 'default' ? null : val === 'on' }),
        ),
        t('cfg.proxyHint'),
      ),
    );
    form.appendChild(adv.node);
    describeService();
    void test();

    pane.append(form);
  };
  void draw();

  return pane;
}

// ---- Skills pane ----------------------------------------------------------

/**
 * The Settings → Skills pane: the precedence-ordered skill-directory list
 * with per-directory discovery (what each root contributes). Add/remove
 * applies immediately — the server rebuilds the agent on every write.
 */
export function buildSkillsPane() {
  const pane = el('div', 'lv-cfg-pane');

  async function render() {
    pane.replaceChildren(el('div', 'lv-cfg-hint', '…'));
    let scan;
    try {
      if (!cfg()) await loadConfig();
      scan = await api.getSkills();
    } catch (err) {
      pane.replaceChildren(el('div', 'lv-cfg-error', String(err.message || err)));
      return;
    }
    const c = cfg();
    /** @type {string[]} */
    const dirs = c.skills.dirs;

    let saving = false;
    /** @param {string[]} next */
    const save = async (next) => {
      if (saving) return;
      saving = true;
      try {
        await api.setSkills({ dirs: next });
        await loadConfig();
        toast(t('cfg.saved'));
      } catch (err) {
        // The re-render below reverts the pane, so the error must outlive
        // it — a toast, matching the model-list actions.
        toast(String(err.message || err), { type: 'error' });
      }
      saving = false;
      render();
    };

    pane.replaceChildren();
    pane.appendChild(el('div', 'lv-cfg-pane-title', t('cfg.skillsTitle')));
    const ro = readOnlyNotice();
    if (ro) pane.appendChild(ro);
    pane.appendChild(el('div', 'lv-cfg-hint lv-skills-intro', t('cfg.skillsIntro')));

    const list = el('div', 'lv-model-list');
    if (!scan.roots.length) {
      list.appendChild(el('div', 'lv-cfg-hint', t('cfg.skillsNone')));
    }
    for (const root of scan.roots) {
      const row = el('div', 'lv-model-row lv-skills-root');
      if (!root.exists) row.classList.add('lv-off');
      const info = el('div', 'lv-model-row-info');

      const name = el('div', 'lv-model-row-name');
      name.appendChild(el('code', 'lv-skills-path', root.path));
      if (root.kind !== 'custom') {
        name.appendChild(el('span', 'lv-badge lv-badge-plain', t('cfg.skillsDefaultBadge')));
      }
      const meta = el('div', 'lv-model-row-meta');
      if (!root.exists) meta.textContent = t('cfg.skillsMissing');
      else if (!root.skills.length && !root.problems.length)
        meta.textContent = t('cfg.skillsEmpty');
      else {
        const parts = [t('cfg.skillsCount', { n: String(root.skills.length) })];
        if (root.problems.length)
          parts.push(t('cfg.skillsProblems', { n: String(root.problems.length) }));
        meta.textContent = parts.join(' · ');
      }
      info.append(name, meta);

      if (root.skills.length || root.problems.length) {
        const details = el('details', 'lv-skills-details');
        details.appendChild(el('summary', '', t('cfg.skillsShow')));
        /** Rows whose description may need the expand toggle. */
        const rows = [];
        for (const s of root.skills) {
          const item = el('div', 'lv-skills-item');
          const head = el('div', 'lv-skills-item-head');
          head.appendChild(el('span', 'lv-skills-item-name', s.name));
          if (s.shadowed) {
            head.appendChild(el('span', 'lv-badge lv-badge-plain', t('cfg.skillsShadowed')));
          }
          // Descriptions are trigger prose and can run long — clamp to two
          // lines so a root stays scannable, and expand in place rather than
          // into a tooltip, which would put the text out of reach of a
          // selection.
          const desc = el('div', 'lv-skills-item-desc', s.description);
          const more = el('button', 'lv-skills-item-more', t('cfg.skillsMore'));
          more.setAttribute('type', 'button');
          more.setAttribute('aria-expanded', 'false');
          more.addEventListener('click', () => {
            const open = item.classList.toggle('lv-open');
            more.textContent = t(open ? 'cfg.skillsLess' : 'cfg.skillsMore');
            more.setAttribute('aria-expanded', String(open));
          });
          head.appendChild(more);
          item.append(head, desc);
          rows.push({ item, desc });
          details.appendChild(item);
        }
        // The toggle is only honest once we know the text overflows, and
        // nothing inside a closed <details> has a layout to measure.
        details.addEventListener('toggle', () => {
          if (!details.open) return;
          for (const { item, desc } of rows) {
            if (item.classList.contains('lv-open')) continue;
            item.classList.toggle('lv-clamped', desc.scrollHeight > desc.clientHeight + 1);
          }
        });
        for (const p of root.problems) {
          details.appendChild(
            el('div', 'lv-skills-item lv-skills-item-problem', `${p.dir}: ${p.error}`),
          );
        }
        info.appendChild(details);
      }
      row.appendChild(info);

      const actions = el('div', 'lv-model-row-actions');
      const del = ghostBtn(t('cfg.skillsRemove'), () =>
        save(dirs.filter((d) => d !== root.path)),
      );
      del.classList.add('lv-danger');
      actions.appendChild(del);
      row.appendChild(actions);
      list.appendChild(row);
    }
    pane.appendChild(list);

    const addRow = el('div', 'lv-skills-add');
    const pathIn = input('', { mono: true, placeholder: t('cfg.skillsPathPlaceholder') });
    const addBtn = el('button', 'lv-btn lv-btn-sm', `＋ ${t('cfg.skillsAdd')}`);
    addBtn.setAttribute('type', 'button');
    const submit = () => {
      const value = pathIn.value.trim();
      if (!value) return;
      save([...dirs, value]);
    };
    addBtn.addEventListener('click', submit);
    pathIn.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        submit();
      }
    });
    addRow.append(pathIn, addBtn);
    pane.appendChild(addRow);

    // Offer to bring back a removed conventional root; restores put the
    // defaults first (their conventional precedence), customs keep order.
    const missingDefaults = scan.defaults.filter((d) => !dirs.includes(d));
    if (missingDefaults.length) {
      pane.appendChild(
        ghostBtn(t('cfg.skillsRestore'), () =>
          save([...scan.defaults, ...dirs.filter((d) => !scan.defaults.includes(d))]),
        ),
      );
    }
  }

  render();
  return pane;
}

// ---- About pane -----------------------------------------------------------

export function buildAboutPane() {
  const pane = el('div', 'lv-cfg-pane');
  pane.appendChild(el('div', 'lv-cfg-pane-title', t('settings.tabAbout')));
  const rows = el('div', 'lv-cfg-about');
  const row = (label, value) => {
    const r = el('div', 'lv-cfg-about-row');
    r.appendChild(el('span', 'lv-cfg-about-label', label));
    if (value instanceof HTMLElement) r.appendChild(value);
    else r.appendChild(el('span', 'lv-cfg-about-value', value));
    return r;
  };
  rows.appendChild(row(t('cfg.aboutVersion'), store.serverInfo?.version || '—'));
  if (store.canConfigure) {
    const scope = cfg()?.scope;
    rows.appendChild(
      row(
        t('cfg.aboutConfig'),
        scope ? `${scope.label}${scope.exists ? '' : ` ${t('cfg.scopeUnsaved')}`}` : '.lovia/config.json',
      ),
    );
    // Where the rest is kept, for backing it up.
    if (scope?.history) rows.appendChild(row(t('cfg.aboutHistory'), scope.history));
    if (scope?.memory && cfg()?.assistant.memory) rows.appendChild(row(t('cfg.aboutMemory'), scope.memory));
  }
  const link = /** @type {HTMLAnchorElement} */ (el('a', 'lv-cfg-about-link', 'github.com/cymoo/lovia'));
  link.href = 'https://github.com/cymoo/lovia';
  link.target = '_blank';
  link.rel = 'noreferrer';
  rows.appendChild(row(t('cfg.aboutDocs'), link));
  pane.appendChild(rows);
  if (store.canConfigure) {
    pane.appendChild(el('div', 'lv-cfg-footnote', t('cfg.aboutConfigNote')));
  }
  return pane;
}

// ---- Composer chip --------------------------------------------------------

/** The chip's own container, once mounted. @type {HTMLElement | null} */
let _chipRoot = null;

/**
 * Draw the chip from the config and the chat's model as they are now. Called
 * by setPick and loadConfig — what the chip shows changes nowhere else.
 */
function drawChip() {
  if (!_chipRoot) return;
  const c = cfg();
  const p = profile();
  const face = chipFace(store.configured, c, p, t);
  drawModelChip(
    _chipRoot,
    {
      configured: store.configured,
      ...face,
      menuTitle: t(store.sessionId ? 'cfg.chatModelTitle' : 'cfg.newChatModelTitle'),
      rows: c ? menuRows(c, p?.id, t) : null,
    },
    chipActions,
  );
}

/**
 * The chip's pick: this chat's model. The default's own entry means "follow
 * the default" (stored as none), so the chat moves with it later.
 * @param {string} id
 */
async function pickModel(id) {
  const c = cfg();
  const value = pickValue(c, id);
  const name = profileName(c.models.find((/** @type {any} */ m) => m.id === id));
  if (!store.sessionId) {
    setPick({ ..._pick, draft: value });
  } else {
    const chat = store.sessionId;
    if (value === _pick.chat) return;
    // A reply on screen now began before this pick, on the model before it.
    const runAtPick = store.streaming ? _runsStarted : null;
    // Shown at once: a message sent from now on asks for it (sendModel).
    setPick({ ..._pick, chat: value });
    const before = _picks.get(chat);
    // One at a time per chat, in the order picked: the server keeps the last
    // to arrive, and that has to be the last one picked.
    const sent = (before ? before.sent.catch(() => {}) : Promise.resolve()).then(() =>
      api.setSessionModel(chat, value),
    );
    const mine = { value, sent };
    _picks.set(chat, mine);
    const row = () => store.sessions.find((s) => s.id === chat);
    // Only the last of picks made in a row says it switched: an earlier one
    // saved on the way would name a model the chip has already left.
    let last = false;
    try {
      await sent;
      last = _picks.get(chat) === mine;
    } catch (err) {
      // Unless a later pick is on its way, show the model the chat is saved
      // on, as the server says (another tab may have changed it); failing
      // that read, the last the list knew.
      const newest = _picks.get(chat) === mine;
      const saved = newest ? await api.getSession(chat).catch(() => null) : null;
      // Only the answer was lost when the server has the pick: saved, then.
      if (!saved || (saved.model ?? null) !== value) {
        if (_picks.get(chat) === mine) {
          _picks.delete(chat);
          const r = row();
          if (r && saved) r.model = saved.model ?? null;
          if (store.sessionId === chat) followChat(chat, saved ?? r);
        }
        // Not refused, and not read back: whether it switched is not known.
        throw Object.assign(err, { unsure: newest && !saved && !err?.status });
      }
      last = _picks.get(chat) === mine;
    } finally {
      if (_picks.get(chat) === mine) _picks.delete(chat);
    }
    // The list's row too: it is what the chip reads on coming back here.
    const r = row();
    if (r) r.model = value;
    // Another chat is on screen by now: the pick was that one's, not this.
    if (store.sessionId !== chat || !last) return;
    // ...and still runs, when the save lands.
    const oldRun = store.streaming && runAtPick === _runsStarted;
    toast(t(oldRun ? 'cfg.modelNextRun' : 'cfg.switched', { name }));
  }
}

// The agent list carries the model id + workspace/vision capabilities the
// composer reads (context popover row, attach button) — refetch after a swap.
export async function refreshAgents() {
  try {
    store.agents = await api.listAgents();
    store.emit('agents-loaded', store.agents);
  } catch {
    /* transient — the next boot resyncs */
  }
}

async function openModelSettings() {
  const { openSettings } = await import('./settings.js');
  openSettings('models');
}

/** @type {import('../chat/model-chip-view.js').ChipActions} */
const chipActions = {
  setup: openModelSettings,
  async canOpen() {
    if (!cfg()) {
      try {
        await loadConfig();
      } catch {
        return false;
      }
    }
    // A new chat's first message is out and its chat not created yet: it went
    // with the draft's model, so a pick now would be silently lost.
    return !(!store.sessionId && store.streaming);
  },
  async pick(id) {
    try {
      await pickModel(id);
    } catch (err) {
      toast(pickError(err, t), { type: 'error' });
    }
  },
  manage: openModelSettings,
};

function initModelChip() {
  // The composer bar's sending end, before the context ring and Send.
  const ring = document.getElementById('context-ring');
  const end = ring?.parentElement;
  if (!ring || !end || _chipRoot) return;
  _chipRoot = el('span', 'lv-model-chip-root');
  end.insertBefore(_chipRoot, ring);
  drawChip();
  // The label needs the config; fetch lazily so embedderless boots stay lean.
  loadConfig().catch(() => {});
}

// ---- wiring ---------------------------------------------------------------

function _onConfigChanged(data) {
  // First configuration from another tab (or this one, races aside): the
  // server just gained its agent — reboot into the normal chat surface.
  if (!store.configured && data?.configured) {
    location.reload();
    return;
  }
  loadConfig()
    .then(() => refreshAgents())
    .catch(() => {});
}

/**
 * Boot the model-config surfaces (chip, hero hook, change events). Called
 * from main.js once /api/info resolved; a no-op unless the server reports
 * features.settings.
 */
export function initModelConfig() {
  if (!store.canConfigure) return;
  initModelChip();
  store.on('config-changed', _onConfigChanged);
  store.on('run-start', () => void _runsStarted++);
  // The open chat's own model: from its list row, then from its detail
  // (a task chat, or one the list doesn't carry).
  store.on('session-id', (/** @type {string | null} */ id) =>
    followChat(id, id ? store.sessions.find((s) => s.id === id) : null),
  );
  store.on('session-meta', (/** @type {any} */ detail) => {
    if (detail?.id === store.sessionId) followChat(detail.id, detail);
  });
  store.on('open-model-settings', openModelSettings);
}

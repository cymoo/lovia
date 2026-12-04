// dialogs.js — the dialogs that add a directory ("Add a workspace") and link
// chats from before chats had one ("Choose a folder"), and the folder
// browser both type a path in. The folder list is core/workspaces.js's.
import { api } from '../core/api.js';
import { t } from '../core/i18n.js';
import { toast } from '../ui/toast.js';
import { icon } from '../ui/icons.js';
import { showDialog } from '../ui/ui.js';
import {
  folderError,
  lastSegment,
  noteRoot,
  parentDir,
  reloadWorkspaces,
  remoteKey,
  workspaceList,
  workspaceName,
} from '../core/workspaces.js';

/** @typedef {import('../core/workspaces.js').Workspace} Workspace */

/**
 * A path input over the folders of the directory being typed — a small folder
 * browser: a click (or Tab / Enter on the highlighted row) steps into a
 * folder, ".." steps out. The list keeps its place and height whatever it
 * holds, so the dialog never moves under the pointer.
 *
 * `host`, when given, says whose folders: it returns the front of a remote
 * location's key ("ssh://box"), '' while that host is still being named
 * (nothing to list yet), or undefined for this machine. `refresh()` lists
 * again after it changed.
 * @param {(path: string) => void} onSubmit
 * @param {() => string | undefined} [host]
 */
function pathInput(onSubmit, host) {
  const _list = workspaceList();
  const wrap = document.createElement('div');
  wrap.className = 'lv-ws-path';
  const input = document.createElement('input');
  input.type = 'text';
  input.className = 'lv-dialog-input';
  // Paths in the list are posix-style, so a drive letter says Windows.
  const windows = /^[A-Za-z]:\//.test(_list?.default || '');
  input.placeholder = t(windows ? 'ws.pathPlaceholderWin' : 'ws.pathPlaceholder');
  input.spellcheck = false;
  input.autocomplete = 'off';
  input.setAttribute('autocapitalize', 'off');
  input.setAttribute('role', 'combobox');
  input.setAttribute('aria-autocomplete', 'list');
  input.setAttribute('aria-expanded', 'true');
  const list = document.createElement('div');
  list.className = 'lv-ws-path-list';
  list.setAttribute('role', 'listbox');
  wrap.append(input, list);

  /** @type {string[]} */
  let options = [];
  let loaded = false;
  // A host's first listing waits on its connection (seconds over SSH):
  // say so, and say why it failed — never "no folders" for a host it
  // couldn't reach.
  let connecting = false;
  /** @type {any} */
  let failed = null;
  let active = -1;
  /** @type {AbortController | null} */
  let inflight = null;
  /** @type {ReturnType<typeof setTimeout> | undefined} */
  let timer;

  /** The rows: the way up first, then the folders found. */
  const rows = () => {
    const up = parentDir(input.value);
    return [
      ...(up ? [{ name: '..', path: up, glyph: 'chevron-left' }] : []),
      ...options.map((path) => ({
        // The folder's own name: the rest is what's already typed.
        name: path.slice(lastSegment(path)) || path,
        path,
        glyph: 'folder',
      })),
    ];
  };
  const draw = () => {
    list.replaceChildren();
    const all = rows();
    all.forEach((row, i) => {
      const opt = document.createElement('div');
      opt.className = 'lv-ws-path-option' + (i === active ? ' lv-active' : '');
      opt.setAttribute('role', 'option');
      opt.setAttribute('aria-selected', String(i === active));
      opt.innerHTML = icon(row.glyph, { size: 14 });
      opt.append(row.name);
      opt.title = row.path;
      opt.addEventListener('pointerdown', (e) => {
        e.preventDefault(); // keep focus in the input
        take(row.path);
      });
      list.appendChild(opt);
      if (i === active) opt.scrollIntoView?.({ block: 'nearest' });
    });
    if (failed) {
      list.appendChild(unreachable(failed, 'lv-ws-path-empty lv-ws-path-error', host?.() || ''));
    } else if (connecting) {
      const wait = document.createElement('div');
      wait.className = 'lv-ws-path-empty';
      wait.textContent = t('ws.connecting');
      list.appendChild(wait);
    } else if (loaded && !options.length) {
      const empty = document.createElement('div');
      empty.className = 'lv-ws-path-empty';
      empty.textContent = t('ws.noFolders');
      list.appendChild(empty);
    }
  };
  const fetchNow = async () => {
    inflight?.abort();
    const ctrl = (inflight = new AbortController());
    const front = host?.();
    if (front === '') {
      // A remote host not named yet: nothing to ask, nothing to show.
      options = [];
      loaded = false;
      failed = null;
      draw();
      return;
    }
    if (front && !loaded && !connecting) {
      connecting = true;
      failed = null;
      draw();
    }
    try {
      // Empty: what's in the home directory, without typing it in for them.
      const found = await api.completeDir(input.value || '~/', {
        signal: ctrl.signal,
        host: front,
      });
      if (ctrl.signal.aborted) return;
      options = Array.isArray(found) ? found : [];
      loaded = true;
      connecting = false;
      failed = null;
      active = -1;
      draw();
    } catch (err) {
      if (ctrl.signal.aborted) return;
      connecting = false;
      // Unreachable: say why in the list. Offline and the like: keep what shows.
      if (/** @type {any} */ (err)?.code === 'workspace_unreachable') {
        failed = err;
        options = [];
        loaded = false;
        active = -1;
      }
      draw();
    }
  };
  const schedule = () => {
    clearTimeout(timer);
    timer = setTimeout(fetchNow, 120);
  };
  /**
   * The place changed (another tab, another host): what is listed belongs
   * to the old one. Drop it now — a folder clicked while the new list is on
   * its way would be taken as a folder over there — then list again.
   */
  const reset = () => {
    clearTimeout(timer);
    inflight?.abort();
    options = [];
    loaded = false;
    connecting = false;
    failed = null;
    active = -1;
    draw();
    void fetchNow();
  };
  /** Step into `path`: it becomes what's typed, and the list shows its folders. */
  const take = (/** @type {string} */ path) => {
    const sep = path.includes('\\') && !path.includes('/') ? '\\' : '/';
    input.value = /[\\/]$/.test(path) ? path : path + sep;
    input.focus();
    void fetchNow();
  };
  input.addEventListener('input', schedule);
  input.addEventListener('focus', () => {
    if (!loaded) void fetchNow();
  });
  input.addEventListener('keydown', (e) => {
    const all = rows();
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      if (!all.length) return;
      e.preventDefault();
      const n = all.length;
      active = (active + (e.key === 'ArrowDown' ? 1 : n - 1) + n) % n;
      draw();
    } else if (e.key === 'Tab' && !e.shiftKey && (active >= 0 || options.length)) {
      // The highlighted row, else the first folder: shell-style completion.
      e.preventDefault();
      take(active >= 0 ? all[active].path : options[0]);
    } else if (e.key === 'Enter') {
      e.preventDefault();
      if (active >= 0 && all[active]) take(all[active].path);
      else onSubmit(input.value.trim());
    }
  });
  /** Say in the list why the host can't be reached (an add that found out). */
  const showUnreachable = (/** @type {any} */ err) => {
    clearTimeout(timer);
    inflight?.abort();
    options = [];
    loaded = false;
    connecting = false;
    failed = err;
    active = -1;
    draw();
  };
  return { wrap, input, refresh: reset, showUnreachable };
}

/**
 * Why a host can't be reached, in two lines: what the server — quoting the
 * host, or Docker — said, then what to check, in the page's language (in
 * place of the server's English hint, which says the same).
 * @param {any} err a `workspace_unreachable` error
 * @param {string} className the box's class
 * @param {string} [front] the location's front ("ssh://box"): what to check
 *   depends on its kind
 */
function unreachable(err, className, front = '') {
  const hint = err?.hint ? ` — ${err.hint}` : '';
  const message = String(err?.message || '');
  const said = hint && message.endsWith(hint) ? message.slice(0, -hint.length) : message;
  const kind = front.slice(0, front.indexOf('://'));
  const check = document.createElement('span');
  check.className = 'lv-ws-unreachable-check';
  check.textContent = t(
    kind === 'ssh'
      ? 'ws.checkSsh'
      : kind === 'docker'
        ? 'ws.checkDocker'
        : kind === 'docker+ssh'
          ? 'ws.checkDockerSsh'
          : 'ws.unreachableCheck',
  );
  const box = document.createElement('div');
  box.className = className;
  box.append(t('ws.errUnreachable', { why: said }), check);
  return box;
}

/** @param {string} text */
function para(text, className = '') {
  const p = document.createElement('p');
  p.className = className;
  p.textContent = text;
  return p;
}

/**
 * Where the folder being added is: this computer, or — on a server that
 * opens remote workspaces — an SSH host, a running container, or one of the
 * hosts it declared. `row` is the control (null when there is only "here");
 * `front()` the front of a remote location's key ("ssh://box"), '' while the
 * host is still to be named, undefined for this computer; `kind()` the tab
 * ('' for this computer).
 * @param {() => void} onChange
 */
function whereRow(onChange) {
  const _list = workspaceList();
  const remotes = _list?.remotes;
  if (!remotes) {
    return {
      row: null,
      front: () => /** @type {string | undefined} */ (undefined),
      kind: () => '',
      problem: () => '',
    };
  }
  const row = document.createElement('div');
  row.className = 'lv-ws-where';
  // Tabs, in the Files panel's look: a handful of choices, all in view.
  const tabs = document.createElement('div');
  tabs.className = 'lv-files-tabs';
  tabs.setAttribute('role', 'tablist');
  tabs.setAttribute('aria-label', t('ws.where'));
  /** @type {[string, string][]} */
  const choices = [['', t('ws.whereLocal')]];
  if (remotes === 'any') {
    choices.push(['ssh', t('ws.whereSsh')], ['docker', t('ws.whereDocker')]);
  } else {
    for (const name of remotes) choices.push([`remote://${name}`, name]);
  }
  let kind = '';
  const host = document.createElement('input');
  host.type = 'text';
  host.className = 'lv-dialog-input lv-ws-where-host';
  host.spellcheck = false;
  host.autocomplete = 'off';
  host.setAttribute('autocapitalize', 'off');
  host.hidden = true;
  // A container's Docker: this computer's, or an SSH host's ("api on box").
  // Empty reads as its placeholder, this computer — the common case.
  const on = document.createElement('span');
  on.className = 'lv-ws-where-on';
  on.textContent = t('ws.dockerOn');
  on.hidden = true;
  const dockerHost = document.createElement('input');
  dockerHost.type = 'text';
  dockerHost.className = 'lv-dialog-input lv-ws-where-host lv-ws-where-docker-host';
  dockerHost.spellcheck = false;
  dockerHost.autocomplete = 'off';
  dockerHost.setAttribute('autocapitalize', 'off');
  dockerHost.placeholder = t('ws.dockerHere');
  dockerHost.title = t('ws.dockerHostLabel');
  dockerHost.setAttribute('aria-label', t('ws.dockerHostLabel'));
  dockerHost.hidden = true;
  const named = () => kind === 'ssh' || kind === 'docker';
  const buttons = choices.map(([value, label]) => {
    const tab = document.createElement('button');
    tab.type = 'button';
    tab.className = 'lv-files-tab';
    tab.setAttribute('role', 'tab');
    tab.textContent = label;
    tab.addEventListener('click', () => choose(value, false));
    tabs.appendChild(tab);
    return tab;
  });
  const paint = () =>
    buttons.forEach((tab, i) => {
      const on = choices[i][0] === kind;
      tab.classList.toggle('lv-active', on);
      tab.setAttribute('aria-selected', String(on));
      tab.tabIndex = on ? 0 : -1; // one tab stop; arrows move within
    });
  /** @param {string} value @param {boolean} byKey — keep the focus on the tabs */
  const choose = (value, byKey) => {
    if (value === kind) return;
    kind = value;
    paint();
    host.hidden = !named();
    host.value = '';
    on.hidden = dockerHost.hidden = kind !== 'docker';
    dockerHost.value = '';
    if (named()) {
      host.placeholder = t(kind === 'ssh' ? 'ws.hostSsh' : 'ws.hostDocker');
      host.setAttribute('aria-label', host.placeholder);
      if (!byKey) host.focus();
    }
    onChange();
  };
  tabs.addEventListener('keydown', (e) => {
    if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
    e.preventDefault();
    const n = choices.length;
    const at = choices.findIndex(([value]) => value === kind);
    const next = (at + (e.key === 'ArrowRight' ? 1 : n - 1)) % n;
    choose(choices[next][0], true);
    buttons[next].focus();
  });
  host.addEventListener('change', onChange);
  dockerHost.addEventListener('change', onChange);
  paint();
  row.append(tabs, host, on, dockerHost);
  const names = () => [host.value.trim(), kind === 'docker' ? dockerHost.value.trim() : ''];
  // One word each, as the server takes them: a "/" would move the key's
  // boundary to another container or folder than the one typed, and no
  // part (of user@name) may look like an option.
  const word = (/** @type {string} */ s) =>
    !/[\s/]/.test(s) && s.split('@').every((part) => !part.startsWith('-'));
  return {
    row,
    front: () => {
      if (!kind) return undefined;
      if (!named()) return kind; // a declared host: "remote://name"
      const [name, at] = names();
      if (!name || !word(name) || !word(at)) return '';
      return at ? `docker+ssh://${at}/${name}` : `${kind}://${name}`;
    },
    kind: () => kind,
    /** Why `front()` is '': the message key to show. */
    problem: () => {
      if (names()[0]) return 'ws.errHostWord';
      return kind === 'docker' ? 'ws.errContainer' : 'ws.errHost';
    },
  };
}

/**
 * The "Add a workspace" dialog. Resolves to the added entry, or null.
 * @returns {Promise<Workspace | null>}
 */
export function addWorkspaceDialog() {
  return new Promise((resolve) => {
    /** @type {Workspace | null} */
    let added = null;
    const body = document.createElement('div');
    body.className = 'lv-ws-dialog';
    const title = document.createElement('h3');
    title.textContent = t('ws.addTitle');
    const error = para('', 'lv-ws-dialog-error');
    error.hidden = true;
    const fail = (/** @type {string} */ message) => {
      error.textContent = message;
      error.hidden = false;
    };
    const where = whereRow(() => {
      error.hidden = true;
      const kind = where.kind();
      hint.textContent = t(
        !kind ? 'ws.addHint' : kind === 'docker' ? 'ws.addDockerHint' : 'ws.addRemoteHint',
      );
      input.placeholder = placeholder();
      input.value = '';
      refresh();
    });
    const submit = async (/** @type {string} */ path) => {
      if (!path) return;
      const front = where.front();
      if (front === '') return fail(t(where.problem()));
      // On a host the location is its key; here, the path as typed.
      const target = front === undefined ? path : remoteKey(front, path);
      if (target === null) return fail(t('ws.errAbsolute'));
      okBtn.disabled = true;
      // A host is asked first (seconds over SSH): the button says so.
      if (front !== undefined) okBtn.textContent = t('ws.connecting');
      try {
        added = await api.addWorkspace(target);
      } catch (err) {
        // A host out of reach is said where its folders would be, once —
        // if the picker still shows that place (not one picked since).
        if (/** @type {any} */ (err)?.code === 'workspace_unreachable') {
          if (where.front() === front) showUnreachable(err);
        } else fail(folderError(err));
        okBtn.disabled = false;
        okBtn.textContent = t('ws.addBtn');
        return;
      }
      await reloadWorkspaces();
      toast(t('ws.added', { name: workspaceName(added?.root) }));
      dialog.close('ok');
    };
    const { wrap, input, refresh, showUnreachable } = pathInput(
      (path) => void submit(path),
      where.front,
    );
    const localPlaceholder = input.placeholder;
    const placeholder = () =>
      where.front() === undefined ? localPlaceholder : t('ws.pathPlaceholder');
    input.addEventListener('input', () => (error.hidden = true));
    // With tabs above it the hint changes per tab: hold its two lines, so
    // the dialog keeps its height and the tabs stay under the pointer.
    const hint = para(
      t('ws.addHint'),
      'lv-ws-dialog-hint' + (where.row ? ' lv-ws-dialog-hint-held' : ''),
    );
    body.append(title, hint, ...(where.row ? [where.row] : []), wrap, error);

    const actions = document.createElement('div');
    actions.className = 'lv-ws-dialog-actions';
    const cancel = document.createElement('button');
    cancel.className = 'lv-btn lv-btn-ghost';
    cancel.textContent = t('dialog.cancel');
    cancel.addEventListener('click', () => dialog.close(''));
    const okBtn = document.createElement('button');
    okBtn.className = 'lv-btn lv-btn-primary';
    okBtn.textContent = t('ws.addBtn');
    okBtn.addEventListener('click', () => void submit(input.value.trim()));
    actions.append(cancel, okBtn);
    const dialog = showDialog({ body, actions, stack: true, onClose: () => resolve(added) });
    setTimeout(() => input.focus(), 50);
  });
}

/**
 * Directories approvals in `id` were given under: where it most likely ran.
 * @param {string} id
 * @returns {Promise<string[]>}
 */
async function grantedRoots(id) {
  try {
    const grants = await api.listGrants(id);
    /** @type {Map<string, number>} */
    const seen = new Map();
    for (const g of grants) {
      const root = JSON.parse(g.context)?.[1];
      if (typeof root === 'string') seen.set(root, (seen.get(root) || 0) + 1);
    }
    return [...seen].sort((a, b) => b[1] - a[1]).map(([root]) => root);
  } catch {
    return [];
  }
}

/**
 * Link chats that predate directories to one, picked in a dialog — the
 * directories approvals were given in first, as a hint, never a default.
 * Resolves true once linked.
 * @param {string[]} ids
 * @returns {Promise<boolean>}
 */
export function linkChats(ids) {
  return new Promise((resolve) => {
    const _list = workspaceList();
    if (!_list || !ids.length) return resolve(false);
    let linked = false;
    const body = document.createElement('div');
    body.className = 'lv-ws-dialog';
    const title = document.createElement('h3');
    title.textContent = t('ws.associateTitle');
    body.append(
      title,
      para(
        ids.length === 1 ? t('ws.associateOne') : t('ws.associateMany', { n: ids.length }),
        'lv-ws-dialog-hint',
      ),
    );
    const choices = document.createElement('div');
    choices.className = 'lv-ws-choices';
    choices.setAttribute('role', 'radiogroup');
    body.appendChild(choices);
    const error = para('', 'lv-ws-dialog-error');
    error.hidden = true;

    const name = `ws-link-${Date.now()}`;
    /** @param {string} value @param {string} label @param {string} [sub] */
    const choice = (value, label, sub) => {
      const row = document.createElement('label');
      row.className = 'lv-ws-choice';
      const radio = document.createElement('input');
      radio.type = 'radio';
      radio.name = name;
      radio.value = value;
      const text = document.createElement('span');
      text.className = 'lv-ws-choice-text';
      const strong = document.createElement('span');
      strong.className = 'lv-ws-choice-name';
      strong.textContent = label;
      text.appendChild(strong);
      if (sub) {
        const small = document.createElement('span');
        small.className = 'lv-ws-choice-sub';
        small.title = sub;
        // Isolated left-to-right inside the right-to-left box that cuts the
        // path at its start: the characters keep their order.
        const bdi = document.createElement('bdi');
        bdi.dir = 'ltr';
        bdi.textContent = sub;
        small.appendChild(bdi);
        text.appendChild(small);
      }
      row.append(radio, text);
      radio.addEventListener('change', () => {
        error.hidden = true;
        other.wrap.hidden = value !== '\u0000other';
        if (!other.wrap.hidden) other.input.focus();
      });
      choices.appendChild(row);
      return radio;
    };
    const draw = (/** @type {string[]} */ hinted) => {
      choices.replaceChildren();
      const listed = workspaceList()?.workspaces || [];
      const order = [...hinted, ...listed.map((w) => w.root).filter((r) => !hinted.includes(r))];
      for (const root of order) {
        const sub = hinted.includes(root) ? `${root} · ${t('ws.recommended')}` : root;
        choice(root, workspaceName(root), sub);
      }
      if (workspaceList()?.can_add) choice('\u0000other', t('ws.other'));
    };
    const submit = async () => {
      const checked = /** @type {HTMLInputElement | null} */ (
        choices.querySelector(`input[name="${name}"]:checked`)
      );
      const root = checked?.value === '\u0000other' ? other.input.value.trim() : checked?.value;
      if (!root) {
        error.textContent = t('ws.pickOne');
        error.hidden = false;
        return;
      }
      okBtn.disabled = true;
      let answer;
      try {
        answer = await api.associateSessions(ids, root);
      } catch (err) {
        error.textContent = folderError(err);
        error.hidden = false;
        okBtn.disabled = false;
        return;
      }
      for (const sid of answer.associated || []) noteRoot(sid, answer.root);
      linked = true;
      await reloadWorkspaces();
      toast(t('ws.associated', { name: workspaceName(answer.root) }));
      dialog.close('ok');
    };
    const other = pathInput(() => void submit());
    other.wrap.hidden = true;
    other.wrap.classList.add('lv-ws-choice-other');
    draw([]);
    // Hinted by where one chat's approvals were given — fetched after the
    // dialog opens, so it never waits on them.
    if (ids.length === 1) {
      void grantedRoots(ids[0]).then((roots) => {
        if (roots.length && dialog.open && !choices.querySelector(':checked')) draw(roots);
      });
    }
    // Under the list, not in it: its suggestions mustn't scroll with it.
    body.append(other.wrap, error);

    const actions = document.createElement('div');
    actions.className = 'lv-ws-dialog-actions';
    const cancel = document.createElement('button');
    cancel.className = 'lv-btn lv-btn-ghost';
    cancel.textContent = t('dialog.cancel');
    cancel.addEventListener('click', () => dialog.close(''));
    const okBtn = document.createElement('button');
    okBtn.className = 'lv-btn lv-btn-primary';
    okBtn.textContent = t('ws.associateBtn');
    okBtn.addEventListener('click', () => void submit());
    actions.append(cancel, okBtn);
    const dialog = showDialog({ body, actions, onClose: () => resolve(linked) });
    // Focus the first choice, not the scrollable list around it (which the
    // browser would otherwise pick, and ring).
    /** @type {HTMLElement | null} */ (choices.querySelector('input'))?.focus();
  });
}

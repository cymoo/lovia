// folder-browser-view.js — a path field over the folders of the directory
// being typed, with Preact: a small folder browser. A click (or Tab / Enter
// on the highlighted row) steps into a folder, ".." steps out. The list keeps
// its place and height whatever it holds, so the dialog never moves under
// the pointer. What it shows and what a key or an answer does is
// folder-browser.js's; this module asks for the listings and draws.
import { useLayoutEffect, useRef, useState } from '../../vendor/preact-hooks.js';
import { api } from '../core/api.js';
import { glyph } from '../ui/glyph.js';
import { cls } from '../ui/form-view.js';
import { html } from '../ui/preact-html.js';
import {
  BROWSE,
  asking,
  browseRows,
  cleared,
  connecting,
  keyAction,
  listFailed,
  listNote,
  listed,
  retyped,
  stepInto,
  unnamed,
} from './folder-browser.js';

/** @typedef {import('./folder-browser.js').Browse} Browse */

/**
 * @typedef {object} FolderBrowser
 * @property {Browse} state
 * @property {import('../../vendor/preact-hooks.js').Ref<HTMLInputElement | null>} input
 * @property {() => string} front Whose folders are listed, as `host` says ('' here).
 * @property {() => void} refresh The place changed: list again.
 * @property {(err: any) => void} showUnreachable Say in the list why the host
 *   can't be reached (an add that found out).
 * @property {(path: string) => void} take Step into `path`.
 * @property {() => void} typed The field's text changed.
 * @property {() => void} focused
 * @property {(e: KeyboardEvent) => void} key
 */

/**
 * A folder browser's state and what it does. Its state is kept in a ref and
 * drawn on change: a key, a timer and a listing's answer each read what is
 * there now, as the field's own text is read from the field.
 *
 * `host`, when given, says whose folders: it returns the front of a remote
 * location's key ("ssh://box"), '' while that host is still being named
 * (nothing to list yet), or undefined for this machine.
 * @param {{ onSubmit: (path: string) => void, host?: () => string | undefined }} props
 * @returns {FolderBrowser}
 */
export function useFolderBrowser({ onSubmit, host }) {
  const state = useRef(BROWSE);
  const [, redraw] = useState(0);
  const input = useRef(/** @type {HTMLInputElement | null} */ (null));
  const latest = useRef({ onSubmit, host });
  latest.current = { onSubmit, host };
  const inflight = useRef(/** @type {AbortController | null} */ (null));
  const timer = useRef(/** @type {ReturnType<typeof setTimeout> | undefined} */ (undefined));

  // Left (the dialog closed): no listing waits to be asked, none on its way is drawn.
  useLayoutEffect(
    () => () => {
      clearTimeout(timer.current);
      inflight.current?.abort();
      state.current = asking(state.current);
    },
    [],
  );

  const front = () => latest.current.host?.();
  /** Draw `next`, with the rows of what the field holds now. @param {Browse} next */
  const draw = (next) => {
    state.current = { ...next, typed: input.current?.value ?? '' };
    redraw((n) => n + 1);
  };
  const fetchNow = async () => {
    inflight.current?.abort();
    const ctrl = (inflight.current = new AbortController());
    state.current = asking(state.current);
    const ask = state.current.asked;
    const where = front();
    if (where === '') return draw(unnamed(state.current));
    const waiting = connecting(state.current, where);
    if (waiting !== state.current) draw(waiting);
    try {
      // Empty: what's in the home directory, without typing it in for them.
      const found = await api.completeDir(input.current?.value || '~/', {
        signal: ctrl.signal,
        host: where,
      });
      const next = listed(state.current, ask, found);
      if (next !== state.current) draw(next);
    } catch (err) {
      const next = listFailed(state.current, ask, err);
      if (next !== state.current) draw(next);
    }
  };
  /** @param {any} [failed] */
  const clear = (failed = null) => {
    clearTimeout(timer.current);
    inflight.current?.abort();
    draw(cleared(state.current, failed));
  };
  const retype = () => {
    const next = retyped(state.current);
    if (next !== state.current) draw(next);
  };
  /** @param {string} path */
  const take = (path) => {
    const field = input.current;
    if (!field) return;
    field.value = stepInto(path);
    retype();
    field.focus();
    void fetchNow();
  };
  return {
    state: state.current,
    input,
    front: () => front() || '',
    refresh: () => {
      clear();
      void fetchNow();
    },
    showUnreachable: clear,
    take,
    typed: () => {
      retype();
      clearTimeout(timer.current);
      timer.current = setTimeout(fetchNow, 120);
    },
    focused: () => {
      // Why a host can't be reached stays said: focus alone changes nothing.
      if (!state.current.loaded && !state.current.failed) void fetchNow();
    },
    key: (e) => {
      const field = input.current;
      const act = keyAction(state.current, field?.value ?? '', e.key, e.shiftKey);
      if (!act) return;
      e.preventDefault();
      if ('active' in act) draw({ ...state.current, active: act.active });
      else if ('take' in act) take(act.take);
      else latest.current.onSubmit((field?.value ?? '').trim());
    },
  };
}

/**
 * The field and its list. `onType`: the field's text changed (besides
 * listing again).
 * @param {{ browser: FolderBrowser, placeholder: string, hidden?: boolean,
 *   extraClass?: string, onType?: () => void }} props
 */
export function FolderBrowserView({ browser, placeholder, hidden = undefined, extraClass = undefined, onType }) {
  const list = useRef(/** @type {HTMLDivElement | null} */ (null));
  const s = browser.state;
  const rows = browseRows(s.typed, s.options);
  const note = listNote(s, browser.front());

  // Only when the highlight or the listing changed: a redraw for anything
  // else leaves the list where it was scrolled.
  useLayoutEffect(() => {
    /** @type {HTMLElement | null | undefined} */ (list.current?.querySelector('.lv-active'))?.scrollIntoView?.({
      block: 'nearest',
    });
  }, [s.active, s.options]);

  return html`
    <div class=${cls('lv-ws-path', extraClass)} hidden=${hidden}>
      <input
        ref=${browser.input}
        type="text"
        class="lv-dialog-input"
        placeholder=${placeholder}
        spellcheck=${false}
        autocomplete="off"
        autocapitalize="off"
        role="combobox"
        aria-autocomplete="list"
        aria-expanded="true"
        onInput=${() => {
          browser.typed();
          onType?.();
        }}
        onFocus=${browser.focused}
        onKeyDown=${browser.key}
      />
      <div ref=${list} class="lv-ws-path-list" role="listbox">
        ${rows.map(
          (row, i) => html`
            <div
              class=${cls('lv-ws-path-option', i === s.active && 'lv-active')}
              role="option"
              aria-selected=${String(i === s.active)}
              title=${row.path}
              onPointerDown=${(/** @type {PointerEvent} */ e) => {
                e.preventDefault(); // keep focus in the field
                browser.take(row.path);
              }}
            >
              ${glyph(row.glyph, 14)}${row.name}
            </div>
          `,
        )}
        ${note &&
        html`
          <div class=${cls('lv-ws-path-empty', note.check && 'lv-ws-path-error')}>
            ${note.text}${note.check && html`<span class="lv-ws-unreachable-check">${note.check}</span>`}
          </div>
        `}
      </div>
    </div>
  `;
}

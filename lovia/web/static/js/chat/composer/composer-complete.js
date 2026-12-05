// A completion menu on the composer's textarea — the `/` skill menu
// (skill-menu.js) and the `@` file menu (file-menu.js) are two of these.
// Focus stays in the textarea (the list is its `aria-activedescendant`);
// ↑/↓ move, Enter or Tab picks, Esc closes until the caret leaves the token.
// A spec says when the menu opens, what it lists and what picking leaves in
// the text; complete-menu.js decides the rest (opening and closing, the
// stale-answer rule, the active option). Here: the textarea's listeners, and
// the menu drawn from that state.
import { render } from '../../../vendor/preact.js';
import { useLayoutEffect, useRef } from '../../../vendor/preact-hooks.js';
import { store } from '../../core/store.js';
import { html } from '../../ui/preact-html.js';
import {
  closed,
  dismissed,
  idle,
  inputAria,
  loaded,
  loading,
  matched,
  menuKey,
  moved,
  placement,
  sections,
  want,
} from './complete-menu.js';

/**
 * @template T
 * @typedef {object} CompleterSpec
 * @property {string} id the menu's element id; options are `${id}-${i}`
 * @property {string} className added to `lv-popup-menu lv-complete-menu`
 * @property {() => string} label the heading, and the list's accessible name
 * @property {(text: string, caret: number) => string | null} query what is
 *   being typed when the caret sits in a token the menu answers, else null
 * @property {() => Promise<{ items: T[], note?: string | null } | null>} load
 *   the list for this opening (once per opening; null or a throw: no menu),
 *   and a line to show under it
 * @property {(items: T[], query: string) => T[]} match
 * @property {(item: T) => import('../../../vendor/preact.js').Child} row an
 *   option's contents
 * @property {(item: T) => string} key what tells an option from the others,
 *   for its row to stay its own as the list is refiltered: a press held
 *   while typing must not end on another option's row
 * @property {(item: T) => string} [group] the heading an option goes under,
 *   for a list in sections (in place of the one `label` heading); options of
 *   one group are next to each other
 * @property {(text: string, caret: number, item: T) => { text: string, caret: number }} insert
 * @property {(item: T) => void} [picked] called once a pick is in the text
 */

/**
 * Draw the menu where `placement` puts it, measured uncut — by its layout
 * size, which its opening animation's scale leaves alone — and its active
 * option in view: uncut for the measure, the menu lost its scroll.
 * @param {HTMLElement} menu
 * @param {HTMLElement} anchor
 */
function place(menu, anchor) {
  menu.style.maxHeight = '';
  const { left, top, maxHeight } = placement(
    anchor.getBoundingClientRect(),
    { width: menu.offsetWidth, height: menu.offsetHeight },
    { width: innerWidth, height: innerHeight },
  );
  menu.style.left = `${left}px`;
  menu.style.top = `${top}px`;
  menu.style.maxHeight = maxHeight === null ? '' : `${maxHeight}px`;
  menu.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: 'nearest' });
}

/**
 * The menu: the options listed, in sections, and the list's note under them.
 * @template T
 * @param {{ spec: CompleterSpec<T>, shown: T[], active: number,
 *   note: string | null | undefined, anchor: HTMLElement, pick: (item: T) => void }} props
 */
function CompleteMenu({ spec, shown, active, note, anchor, pick }) {
  const menu = useRef(/** @type {HTMLElement | null} */ (null));
  useLayoutEffect(() => {
    const m = /** @type {HTMLElement} */ (menu.current);
    m.showPopover();
    const onResize = () => place(m, anchor);
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, []);
  useLayoutEffect(() => {
    const m = /** @type {HTMLElement} */ (menu.current);
    place(m, anchor);
  });
  const label = spec.label();
  return html`
    <div
      ref=${menu}
      id=${spec.id}
      class=${`lv-popup-menu lv-complete-menu ${spec.className}`}
      role="listbox"
      aria-label=${label}
      popover="manual"
      onPointerDown=${(/** @type {Event} */ e) => e.preventDefault()}
    >
      ${sections(shown, label, spec.group).map(({ heading, rows }) => [
        html`<div class="lv-popup-menu-heading">${heading}</div>`,
        rows.map(
          ({ item, index }) => html`
            <button
              key=${spec.key(item)}
              type="button"
              tabindex="-1"
              id=${`${spec.id}-${index}`}
              class="lv-popup-menu-item lv-complete-menu-item"
              role="option"
              aria-selected=${String(index === active)}
              onClick=${() => pick(item)}
            >
              ${spec.row(item)}
            </button>
          `,
        ),
      ])}
      ${note ? html`<div class="lv-complete-menu-note">${note}</div>` : null}
    </div>
  `;
}

/**
 * Wire a completion menu to the composer's textarea.
 * @template T
 * @param {HTMLTextAreaElement} input
 * @param {CompleterSpec<T>} spec
 */
export function initCompleter(input, spec) {
  // The composer's visible box, which the form pads.
  const anchor = /** @type {HTMLElement} */ (input.closest('.lv-composer-inner') ?? input);
  // The menu's root, a box of none: the menu itself is a popover.
  const root = document.createElement('div');
  root.className = 'lv-complete-root';
  document.body.append(root);
  /** @type {import('./complete-menu.js').Completion<T>} */
  let state = idle();

  input.setAttribute('aria-autocomplete', 'list');

  /** @param {import('./complete-menu.js').Completion<T>} next */
  function set(next) {
    const was = state.open;
    state = next;
    if (!was && !next.open) return;
    render(
      next.open
        ? html`
            <${CompleteMenu}
              spec=${spec}
              shown=${next.shown}
              active=${next.active}
              note=${next.list?.note}
              anchor=${anchor}
              pick=${pick}
            />
          `
        : null,
      root,
    );
    for (const [name, value] of inputAria(spec.id, next.open, next.active)) {
      if (value === null) input.removeAttribute(name);
      else input.setAttribute(name, value);
    }
  }

  // Every way out of an opening: the caret leaving the token, a send (which
  // clears the box without an input event), blur, another chat.
  const close = () => set(closed(state));

  async function update() {
    const query = spec.query(input.value, input.selectionEnd ?? 0);
    const todo = want(state, query, input.selectionStart === input.selectionEnd);
    if (todo === 'close') return close();
    if (todo === 'match') return set(matched(state, spec.match(state.list.items, query)));
    if (todo !== 'load') return;
    set(loading(state));
    const ticket = state.opening;
    let got = null;
    try {
      got = await spec.load();
    } catch {
      // No menu beats a broken one: the text still sends as typed.
    }
    const next = loaded(state, ticket, got);
    if (!next) return; // closed meanwhile: a later opening loads for itself
    set(next);
    // The caret may have moved on while the list was on its way.
    if (next.list) return update();
  }

  /** @param {T} item */
  function pick(item) {
    const next = spec.insert(input.value, input.selectionEnd ?? 0, item);
    close();
    input.value = next.text;
    input.setSelectionRange(next.caret, next.caret);
    input.focus();
    // The composer's own listeners: autoresize, Send enabled, the saved draft.
    input.dispatchEvent(new Event('input', { bubbles: true }));
    spec.picked?.(item);
  }

  // Capturing, so it runs before the composer's Enter-to-send handler on
  // the same textarea, which it then keeps from seeing a key it claimed.
  input.addEventListener(
    'keydown',
    (e) => {
      const key = state.open ? menuKey(e) : null;
      if (!key) return;
      if (key === 'pick') pick(state.shown[state.active]);
      else if (key === 'dismiss') set(dismissed(state));
      else set(moved(state, key));
      e.preventDefault();
      e.stopImmediatePropagation();
    },
    true,
  );
  input.addEventListener('input', () => void update());
  // Caret moves that type nothing: a click, ←/→, Home/End.
  input.addEventListener('click', () => void update());
  input.addEventListener('keyup', (e) => {
    if (['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(e.key)) void update();
  });
  input.addEventListener('blur', close);
  input.form?.addEventListener('submit', close);
  for (const event of ['session-switched', 'new-chat', 'agent-changed', 'workspace-scope-changed']) {
    store.on(event, close);
  }
}

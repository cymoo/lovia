// appearance-pane-view.js — Settings → Appearance: how this browser draws lovia. Theme
// (ui/theme.js keeps it), and a few looks kept in localStorage as one object:
// accent, background tone, message text size, message font, chat width.
// What it decides is appearance-pane.js's; the pane is drawn with Preact.
//
// Each look is an attribute on <html> (`data-lv-accent="blue"`), set only
// when it isn't the default, and styles.css maps it to tokens — so a page
// that never opened this tab carries no attribute, and a deployer's own
// tokens still decide its defaults. index.html sets them before first paint
// (its inline script mirrors applyAppearance below).
import { render } from '../../vendor/preact.js';
import { useState } from '../../vendor/preact-hooks.js';
import { t } from '../core/i18n.js';
import { setThemePref, syncThemeColor, themePref } from '../ui/theme.js';
import { Segmented, SettingsGroup, SettingsRow } from '../ui/form-view.js';
import { html } from '../ui/preact-html.js';
import { DEFAULT, LOOKS, keptLooks, nothingToReset, readLooks } from './appearance-pane.js';

const KEY = 'lovia-appearance';
// Until this tab existed, General kept the text size under its own key.
const OLD_SIZE_KEY = 'lovia-text-size';

/** @returns {Record<string, string>} The saved looks, unknown values dropped. */
export function appearance() {
  /** @type {Record<string, unknown>} */
  let saved = {};
  try {
    saved = JSON.parse(localStorage.getItem(KEY) || '{}') || {};
  } catch {
    /* unreadable: every look at its default */
  }
  return readLooks(saved);
}

/** Put the saved looks on <html>: an attribute per look not at its default. */
function applyAppearance(looks = appearance()) {
  const root = document.documentElement;
  for (const look of Object.keys(LOOKS)) {
    const v = looks[look];
    if (v && v !== DEFAULT) root.setAttribute(`data-lv-${look}`, v);
    else root.removeAttribute(`data-lv-${look}`);
  }
  syncThemeColor(); // the tone moves the canvas the browser chrome matches
}

/** @param {Record<string, string>} looks */
function save(looks) {
  const kept = keptLooks(looks);
  try {
    if (Object.keys(kept).length) localStorage.setItem(KEY, JSON.stringify(kept));
    else localStorage.removeItem(KEY);
  } catch {
    /* storage disabled: the look holds for this page only */
  }
  applyAppearance(looks);
}

/** Carry General's old text size over once, then apply what is saved. */
export function initAppearance() {
  try {
    const old = localStorage.getItem(OLD_SIZE_KEY);
    if (old !== null) {
      localStorage.removeItem(OLD_SIZE_KEY);
      const looks = appearance();
      if ((old === 'sm' || old === 'lg') && looks.size === DEFAULT) save({ ...looks, size: old });
    }
  } catch {
    /* storage disabled: nothing to carry over */
  }
  applyAppearance();
}

// ---- The pane ----------------------------------------------------------------

let _groups = 0;

/**
 * A row of radio choices drawn as the caller likes — swatches, preview
 * cards. Native radios underneath, so arrow keys move between them.
 * @param {{ label: string, values: string[], value: string, face: (v: string) => any,
 *   onPick: (v: string) => void, className: string }} props
 */
function Choices({ label, values, value, face, onPick, className }) {
  const [name] = useState(() => `lv-look-${++_groups}`);
  return html`
    <div
      class=${className}
      role="radiogroup"
      aria-label=${label}
    >
      ${values.map(
        (v) => html`
          <label
            key=${v}
            class="lv-look-choice"
            data-value=${v}
          >
            <input
              type="radio"
              name=${name}
              value=${v}
              checked=${v === value}
              onChange=${(/** @type {any} */ e) => e.currentTarget.checked && onPick(v)}
            />
            ${face(v)}
          </label>
        `,
      )}
    </div>
  `;
}

/** A tiny window in a theme: sidebar, two lines of text, the composer. @param {string} mode */
const thumb = (mode) => html`
  <span
    class="lv-theme-thumb"
    data-mode=${mode}
  >
    <span class="lv-theme-thumb-side"></span>
    <span class="lv-theme-thumb-main"><i></i><i></i><i></i><b></b></span>
  </span>
`;

/** @param {string} mode */
const themeCard = (mode) => html`
  <span class="lv-theme-card">
    <span class="lv-theme-card-pic">
      ${mode === 'system' ? [thumb('light'), thumb('dark')] : thumb(mode)}
    </span>
    <span class="lv-theme-card-name">${t(`settings.theme${mode[0].toUpperCase()}${mode.slice(1)}`)}</span>
  </span>
`;

/** Reset draws the looks anew, at their defaults. */
function AppearancePane() {
  const [drawn, setDrawn] = useState(0);
  return html`
    <${Looks}
      key=${drawn}
      onReset=${() => setDrawn((n) => n + 1)}
    />
  `;
}

/** @param {{ onReset: () => void }} props */
function Looks({ onReset }) {
  // What each control shows: as picked. What is kept (the swatches' hints,
  // Reset) is read back from storage.
  const [picked, setPicked] = useState(
    () => /** @type {Record<string, string>} */ ({ theme: themePref(), ...appearance() }),
  );
  const kept = appearance();
  const pick = (/** @type {string} */ look) => (/** @type {string} */ v) => {
    save({ ...appearance(), [look]: v });
    setPicked((p) => ({ ...p, [look]: v }));
  };
  const pickTheme = (/** @type {string} */ mode) => {
    setThemePref(mode);
    setPicked((p) => ({ ...p, theme: mode }));
  };
  const reset = () => {
    setThemePref('system');
    save({});
    onReset();
  };

  // Swatches name their choice in a tooltip; the row says the current one.
  const swatches = (/** @type {string} */ look, /** @type {string} */ title) => html`
    <${SettingsRow}
      label=${title}
      hint=${t(`settings.look.${look}.${kept[look]}`)}
      group=${true}
    >
      <${Choices}
        label=${title}
        values=${LOOKS[look]}
        value=${picked[look]}
        className="lv-swatches"
        onPick=${pick(look)}
        face=${(/** @type {string} */ v) => html`
          <span
            class=${`lv-swatch lv-swatch-${look}`}
            data-value=${v}
            title=${t(`settings.look.${look}.${v}`)}
          ></span>
        `}
      />
    <//>
  `;
  const seg = (/** @type {string} */ look, /** @type {string} */ title, /** @type {string} */ hint) => html`
    <${SettingsRow}
      label=${title}
      hint=${hint}
      group=${true}
    >
      <${Segmented}
        label=${title}
        options=${LOOKS[look].map((v) => [v, t(`settings.look.${look}.${v}`)])}
        value=${picked[look]}
        onPick=${pick(look)}
      />
    <//>
  `;

  return html`
    <${SettingsGroup}>
      <${SettingsRow}
        label=${t('settings.theme')}
        group=${true}
        extra="lv-settings-row-theme"
      >
        <${Choices}
          label=${t('settings.theme')}
          values=${['light', 'dark', 'system']}
          value=${picked.theme}
          className="lv-theme-cards"
          onPick=${pickTheme}
          face=${themeCard}
        />
      <//>
    <//>
    <${SettingsGroup}>
      ${swatches('accent', t('settings.look.accent'))}
      ${swatches('tone', t('settings.look.tone'))}
    <//>
    <${SettingsGroup}>
      ${seg('size', t('settings.textSize'), undefined)}
      ${seg('font', t('settings.look.font'), t('settings.look.fontHint'))}
      ${seg('width', t('settings.look.width'), t('settings.look.widthHint'))}
    <//>
    <button
      type="button"
      class="lv-btn lv-btn-ghost lv-btn-sm lv-look-reset"
      hidden=${nothingToReset(themePref(), kept)}
      onClick=${reset}
    >
      ${t('settings.look.reset')}
    </button>
  `;
}

/** The Appearance pane. @returns {{ node: HTMLElement, dispose: () => void }} */
export function buildAppearancePane() {
  const node = document.createElement('div');
  node.className = 'lv-settings-panel';
  render(html`<${AppearancePane} />`, node);
  return { node, dispose: () => render(null, node) };
}

// An empty chat: the welcome view, or the setup hero while there is no model.
//
// Both go into the transcript as #empty-state, which the chat's own code
// removes by id when a message goes out. The hero is a component drawn into
// it; the welcome is the server's (its `welcome` block, a deployer's
// overrides included) and is copied from its template as it is.
import { render } from '../../vendor/preact.js';
import { useLayoutEffect, useState } from '../../vendor/preact-hooks.js';
import { applyStaticI18n, t } from '../core/i18n.js';
import { store } from '../core/store.js';
import { cfg } from '../settings/config.js';
import { setupWords } from '../settings/models-pane.js';
import { html } from '../ui/preact-html.js';

/** The first-run setup hero's insides; the config names its file once loaded. */
function SetupHero() {
  const [config, setConfig] = useState(cfg);
  useLayoutEffect(() => {
    const off = store.on('config-loaded', () => setConfig(cfg()));
    setConfig(cfg()); // what loaded before the listener did
    return off;
  }, []);
  const words = setupWords(store.canConfigure, config, t);
  return html`
    <div class="lv-setup-hero-glyph">◈</div>
    <h2>${t('cfg.heroTitle')}</h2>
    <p>${words.body}</p>
    <button
      type="button"
      class="lv-btn lv-btn-primary lv-setup-hero-cta"
      onClick=${() => store.emit('open-model-settings')}
    >
      ${t('cfg.heroCta')}
    </button>
    ${words.alt && html`<div class="lv-setup-hero-alt">${words.alt}</div>`}
  `;
}

/** Render the empty-state (welcome) view — title, description, example prompts — into the transcript. */
export function renderEmptyState() {
  const transcript = document.getElementById('transcript');
  if (!transcript) return;
  const empty = document.createElement('div');
  if (store.hasModels && !store.configured) {
    // Shown instead of the welcome view until the server has a model to
    // chat with (only where Settings configures the models).
    empty.className = 'lv-empty-state lv-setup-hero';
    empty.id = 'empty-state';
    render(html`<${SetupHero} />`, empty);
    transcript.replaceChildren(empty);
    return;
  }
  // The server renders the welcome (its `welcome` block, overrides included)
  // into the page once and into this template; restore it from there.
  empty.className = 'lv-empty-state';
  empty.id = 'empty-state';
  empty.dataset.part = 'welcome';
  const tmpl = /** @type {HTMLTemplateElement | null} */ (document.getElementById('tmpl-welcome'));
  if (tmpl) {
    const content = /** @type {DocumentFragment} */ (tmpl.content.cloneNode(true));
    applyStaticI18n(content);
    empty.appendChild(content);
  }
  transcript.replaceChildren(empty);
}

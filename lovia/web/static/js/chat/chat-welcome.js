// An empty chat: the welcome view, or the setup hero while there is no model.
//
// Both go into the transcript as #empty-state, which the chat's own code
// removes by id when a message goes out. The hero is a component drawn into
// it; the welcome is the server's (its `welcome` block, a deployer's
// overrides included) and is copied from its template as it is.
import { render } from '../../vendor/preact.js';
import { applyStaticI18n, t } from '../core/i18n.js';
import { store } from '../core/store.js';
import { html } from '../ui/preact-html.js';

/** The first-run setup hero's insides. */
function SetupHero() {
  return html`
    <div class="lv-setup-hero-glyph">◈</div>
    <h2>${t('cfg.heroTitle')}</h2>
    <p>${t('cfg.heroBody')}</p>
    <button
      type="button"
      class="lv-btn lv-btn-primary lv-setup-hero-cta"
      onClick=${() => store.emit('open-model-settings')}
    >
      ${t('cfg.heroCta')}
    </button>
    <div class="lv-setup-hero-alt">${t('cfg.heroAlt')}</div>
  `;
}

/** Render the empty-state (welcome) view — title, description, example prompts — into the transcript. */
export function renderEmptyState() {
  const transcript = document.getElementById('transcript');
  if (!transcript) return;
  const empty = document.createElement('div');
  if (store.canConfigure && !store.configured) {
    // Shown instead of the welcome view until the server has a model to
    // chat with (CLI default agent only).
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

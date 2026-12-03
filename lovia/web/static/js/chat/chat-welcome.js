// An empty chat: the welcome view, or the setup hero while there is no model.
import { applyStaticI18n, t } from '../core/i18n.js';
import { store } from '../core/store.js';

/** The first-run setup hero: shown instead of the welcome view until the
 * server has a model to chat with (CLI default agent only). */
function renderSetupHero(transcript) {
  const hero = document.createElement('div');
  hero.className = 'lv-empty-state lv-setup-hero';
  hero.id = 'empty-state';
  const glyph = document.createElement('div');
  glyph.className = 'lv-setup-hero-glyph';
  glyph.textContent = '◈';
  const h2 = document.createElement('h2');
  h2.textContent = t('cfg.heroTitle');
  const p = document.createElement('p');
  p.textContent = t('cfg.heroBody');
  const cta = document.createElement('button');
  cta.type = 'button';
  cta.className = 'lv-btn lv-btn-primary lv-setup-hero-cta';
  cta.textContent = t('cfg.heroCta');
  cta.addEventListener('click', () => store.emit('open-model-settings'));
  const alt = document.createElement('div');
  alt.className = 'lv-setup-hero-alt';
  alt.textContent = t('cfg.heroAlt');
  hero.append(glyph, h2, p, cta, alt);
  transcript.replaceChildren(hero);
}

/** Render the empty-state (welcome) view — title, description, example prompts — into the transcript. */
export function renderEmptyState() {
  const transcript = document.getElementById('transcript');
  if (!transcript) return;
  if (store.canConfigure && !store.configured) {
    renderSetupHero(transcript);
    return;
  }
  // The server renders the welcome (its `welcome` block, overrides included)
  // into the page once and into this template; restore it from there.
  const empty = document.createElement('div');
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

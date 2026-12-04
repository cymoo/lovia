// Settings → About with Preact: the version, where the server keeps its
// config, chat history and memory, and the docs. What it says is
// about-pane.js's.
import { render } from '../../vendor/preact.js';
import { useLayoutEffect, useState } from '../../vendor/preact-hooks.js';
import { t } from '../core/i18n.js';
import { store } from '../core/store.js';
import { html } from '../ui/preact-html.js';
import { aboutRows } from './about-pane.js';
import { cfg } from './model-config.js';

/** Drawn anew on every `config-loaded`: one that arrives after the tab opened too. */
function AboutPane() {
  const [config, setConfig] = useState(cfg);
  useLayoutEffect(() => {
    const off = store.on('config-loaded', () => setConfig(cfg()));
    setConfig(cfg()); // what loaded before the listener did
    return off;
  }, []);
  const rows = aboutRows(store.serverInfo, store.canConfigure, config, t);
  return html`
    <div class="lv-cfg-pane-title">${t('settings.tabAbout')}</div>
    <div class="lv-cfg-about">
      ${rows.map(
        ([label, value]) => html`
          <div class="lv-cfg-about-row">
            <span class="lv-cfg-about-label">${label}</span>
            <span class="lv-cfg-about-value">${value}</span>
          </div>
        `,
      )}
      <div class="lv-cfg-about-row">
        <span class="lv-cfg-about-label">${t('cfg.aboutDocs')}</span>
        <a
          class="lv-cfg-about-link"
          href="https://github.com/cymoo/lovia"
          target="_blank"
          rel="noreferrer"
        >
          github.com/cymoo/lovia
        </a>
      </div>
    </div>
    ${store.canConfigure && html`<div class="lv-cfg-footnote">${t('cfg.aboutConfigNote')}</div>`}
  `;
}

/** @returns {{ node: HTMLElement, dispose: () => void }} */
export function buildAboutPane() {
  const node = document.createElement('div');
  node.className = 'lv-cfg-pane';
  render(html`<${AboutPane} />`, node);
  return { node, dispose: () => render(null, node) };
}

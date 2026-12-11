// Settings → About with Preact: the version, where the server keeps its
// config, chat history and memory, and the docs. What it says is
// about-pane.js's.
import { render } from '../../vendor/preact.js';
import { useLayoutEffect, useState } from '../../vendor/preact-hooks.js';
import { t } from '../core/i18n.js';
import { store } from '../core/store.js';
import { copyToClipboard } from '../ui/copy.js';
import { icon } from '../ui/icons.js';
import { html } from '../ui/preact-html.js';
import { aboutRows } from './about-pane.js';
import { cfg } from './config.js';
import { markUpdateSeen } from './update-notice-view.js';

/**
 * Under the version: the newer release, and the command that installs it.
 * @param {{ update: { latest: string, command: string } }} props
 */
function UpdateNote({ update }) {
  const [copied, setCopied] = useState(false);
  useLayoutEffect(() => markUpdateSeen(update.latest), [update.latest]);
  useLayoutEffect(() => {
    if (!copied) return;
    const timer = setTimeout(() => setCopied(false), 2000);
    return () => clearTimeout(timer);
  }, [copied]);
  const label = t(copied ? 'chat.copied' : 'chat.copyCode');
  return html`
    <div class="lv-cfg-update">
      <div class="lv-cfg-update-text">${t('cfg.aboutUpdate', { version: update.latest })}</div>
      <div class="lv-cfg-update-cmd">
        <code>${update.command}</code>
        <button
          type="button"
          class="lv-cfg-update-copy"
          title=${label}
          aria-label=${label}
          onClick=${() => copyToClipboard(update.command).then(setCopied)}
          dangerouslySetInnerHTML=${{ __html: icon(copied ? 'check' : 'copy', { size: 14 }) }}
        ></button>
      </div>
    </div>
  `;
}

/** Drawn anew on every `config-loaded`: one that arrives after the tab opened too. */
function AboutPane() {
  const [config, setConfig] = useState(cfg);
  useLayoutEffect(() => {
    const off = store.on('config-loaded', () => setConfig(cfg()));
    setConfig(cfg()); // what loaded before the listener did
    return off;
  }, []);
  const rows = aboutRows(store.serverInfo, store.hasModels, config, t);
  const update = store.serverInfo?.update;
  return html`
    <div class="lv-cfg-pane-title">${t('settings.tabAbout')}</div>
    <div class="lv-cfg-about">
      ${rows.map(
        ([label, value], i) => html`
          <div class="lv-cfg-about-row">
            <span class="lv-cfg-about-label">${label}</span>
            <div class="lv-cfg-about-value">
              ${value}${i === 0 && update ? html`<${UpdateNote} update=${update} />` : null}
            </div>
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

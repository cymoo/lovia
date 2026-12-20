// What extensions say outside Settings: how a change ended, and a tag beside
// Settings while a restart is owed. The one thing main.js starts of them.
import { t } from '../core/i18n.js';
import { toast } from '../ui/toast.js';
import { RESTARTED_KEY, read, subscribe, whenSettled } from './changes.js';
import { restartOwed } from './model.js';
import { paneOpen } from './pane.js';

/** @type {HTMLButtonElement | null} */
let tag = null;

/** @param {boolean} owed @param {() => void} open */
function drawTag(owed, open) {
  if (!owed) {
    tag?.remove();
    tag = null;
    return;
  }
  const foot = document.getElementById('settings-btn')?.parentElement;
  if (tag || !foot) return;
  tag = document.createElement('button');
  tag.type = 'button';
  tag.className = 'lv-update-tag lv-ext-tag';
  tag.dataset.part = 'extensions-tag';
  tag.textContent = t('ext.tag');
  tag.title = t('ext.tagTitle');
  tag.setAttribute('aria-label', t('ext.tagTitle'));
  tag.addEventListener('click', open);
  foot.appendChild(tag);
}

/**
 * Nothing where the server installs no extension.
 * @param {{ features?: { extensions?: boolean } } | null} info
 * @param {() => void} open Opens Settings on Extensions.
 */
export function initExtensions(info, open) {
  // Back where "Restart now" was clicked, once: each row says how it went.
  const restarted = sessionStorage.getItem(RESTARTED_KEY);
  sessionStorage.removeItem(RESTARTED_KEY);
  if (!info?.features?.extensions) return;
  subscribe(({ listing, restart }) => drawTag(!!listing && !restart && restartOwed(listing.extensions), open));
  whenSettled(({ action }, failed) => {
    if (paneOpen() && failed) return; // its row says why
    const install = action === 'install';
    if (failed) {
      toast(t(install ? 'ext.installFailed' : 'ext.updateFailed'), {
        type: 'error',
        action: { label: t('ext.why'), run: open },
      });
    } else {
      toast(t(install ? 'ext.installed' : 'ext.updated'));
    }
  });
  void read();
  if (restarted) open();
}

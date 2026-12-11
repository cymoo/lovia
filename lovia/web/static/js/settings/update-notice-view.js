// The sidebar's "new version" tag beside Settings; it opens About. What
// decides it is update-notice.js's.
//
// The server asks PyPI at most every 8 hours, in the background of an
// /api/info read, so the page reads /api/info once more FOLLOW_UP after a
// read (that check's answer), and a tab left open reads it again when it
// comes back to the front (at most every REREAD_EVERY).
import { api } from '../core/api.js';
import { t } from '../core/i18n.js';
import { store } from '../core/store.js';
import { SEEN_KEY, rereadDue, tagShown } from './update-notice.js';

/** @type {{ latest: string, command: string } | null} */
let update = null;
/** @type {HTMLButtonElement | null} */
let tag = null;
let lastRead = 0;
let openAbout = () => {};

function seen() {
  try {
    return localStorage.getItem(SEEN_KEY);
  } catch {
    return null;
  }
}

function draw() {
  if (!tagShown(update, seen())) {
    tag?.remove();
    tag = null;
    return;
  }
  const foot = document.getElementById('settings-btn')?.parentElement;
  if (!foot) return;
  if (!tag) {
    tag = document.createElement('button');
    tag.type = 'button';
    tag.className = 'lv-update-tag';
    tag.dataset.part = 'update-tag';
    tag.textContent = t('nav.updateTag');
    tag.addEventListener('click', () => openAbout());
    foot.appendChild(tag);
  }
  const label = t('nav.updateTitle', { version: update?.latest || '' });
  tag.title = label;
  tag.setAttribute('aria-label', label);
}

/** About showed `version`: the tag waits for a later one. */
export function markUpdateSeen(version) {
  try {
    localStorage.setItem(SEEN_KEY, version);
  } catch {
    // private mode: the tag stays until the page reloads
  }
  draw();
}

const FOLLOW_UP = 15 * 1000;

function read() {
  api.info().then(
    (fresh) => {
      update = fresh?.update ?? null;
      if (store.serverInfo) store.serverInfo.update = update;
      draw();
    },
    () => {},
  );
}

/**
 * @param {{ update?: { latest: string, command: string } | null } | null} info
 * @param {() => void} open Opens Settings on About.
 */
export function initUpdateNotice(info, open) {
  openAbout = open;
  update = info?.update ?? null;
  lastRead = Date.now();
  draw();
  setTimeout(read, FOLLOW_UP);
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState !== 'visible' || !rereadDue(Date.now(), lastRead)) return;
    lastRead = Date.now();
    read();
    setTimeout(read, FOLLOW_UP);
  });
}

// How an attachment shows and opens: its chip in the composer's tray, its
// view in a sent message, its thumbnail in the queue strip.
import { t } from '../../core/i18n.js';
import { store } from '../../core/store.js';
import { api } from '../../core/api.js';
import { icon } from '../../ui/icons.js';
import { openImageLightbox } from '../../ui/dialog.js';
import { attachmentLabel, attachmentMeta } from './attachment-face.js';
import { drawTray } from './attach-tray-view.js';

/**
 * Where an attachment's bytes are served: an upload's from its chat's folder
 * (a reloaded turn's: the chat on screen, whose forks share the folder), a
 * workspace file's from the workspace.
 * @param {{ path?: string, name?: string, owner?: string }} att
 * @returns {string | null}
 */
function attachmentHref(att, download = false) {
  if (att.path) return api.workspaceRawUrl({ agent: store.agent, path: att.path, download });
  const owner = att.owner || store.sessionId;
  return owner && att.name ? api.attachmentUrl(owner, att.name, { download }) : null;
}

/**
 * Open an attachment where it reads best: an image in the lightbox, a
 * workspace file in the Files panel's viewer, an upload — the chat's, not the
 * workspace's — in a preview over the chat.
 * @param {{ path?: string, name?: string, owner?: string }} att
 * @param {boolean} image
 */
function previewAttachment(att, image) {
  const href = attachmentHref(att);
  if (!href) return;
  if (image) {
    openImageLightbox(href, { alt: att.name || '', downloadHref: attachmentHref(att, true) });
  } else if (att.path) {
    store.emit('open-workspace-file', { path: att.path });
  } else {
    store.emit('preview-upload', {
      name: att.name || '',
      url: href,
      download: attachmentHref(att, true),
    });
  }
}

// A file card's insides — icon, name, "EXT · size" — for the sent message;
// the composer tray draws the same (attach-tray-view.js), so a file looks the
// same before and after send.
function fileCardParts(att) {
  const ic = document.createElement('span');
  ic.className = 'lv-attach-ic';
  ic.innerHTML = icon(att.kind === 'image' ? 'image' : 'file-text', { size: 18 });
  const info = document.createElement('span');
  info.className = 'lv-attach-info';
  const name = document.createElement('span');
  name.className = 'lv-attach-name';
  name.textContent = attachmentLabel(att);
  const meta = document.createElement('span');
  meta.className = 'lv-attach-meta';
  meta.textContent = attachmentMeta(att);
  info.append(name, meta);
  return [ic, info];
}

/**
 * Draw the composer's tray (#attach-tray) with `atts`, the open chat's; each
 * chip opens where the sent message's would. `remove(i)`: the chip at `i`
 * was removed.
 * @param {HTMLElement} tray
 * @param {any[]} atts
 * @param {(i: number) => void} remove
 */
export function drawAttachTray(tray, atts, remove) {
  drawTray(
    tray,
    atts.map((att, i) => ({
      att,
      href: att.uploading ? null : attachmentHref(att),
      open: (/** @type {boolean} */ image) => previewAttachment(att, image),
      remove: () => remove(i),
    })),
  );
}

// Attachment views at the top of a user bubble (live send + history replay):
// the images on one row, the file cards on the next.
export function makeAttachmentsBlock(attachments) {
  const wrap = document.createElement('div');
  wrap.className = 'lv-msg-attachments';
  const images = document.createElement('div');
  images.className = 'lv-msg-attach-images';
  const files = document.createElement('div');
  files.className = 'lv-msg-attach-files';
  for (const att of attachments) {
    const view = makeAttachmentView(att);
    (view.classList.contains('lv-msg-attach-image') ? images : files).appendChild(view);
  }
  for (const row of [images, files]) if (row.childElementCount) wrap.appendChild(row);
  return wrap;
}

function makeAttachmentView(att) {
  const url = attachmentHref(att) || att.src || null;
  if (att.kind === 'image' && url) {
    // Click opens the image in an in-app lightbox rather than a new tab. The
    // href stays set so cmd/ctrl-click can still open the raw image, and so it
    // degrades to a plain link without JS.
    const a = document.createElement('a');
    a.href = url;
    a.target = '_blank';
    a.rel = 'noopener';
    a.className = 'lv-msg-attach-image';
    a.addEventListener('click', (e) => {
      if (e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
      e.preventDefault();
      const downloadHref = attachmentHref(att, true) || url;
      openImageLightbox(url, { alt: att.name || '', downloadHref });
    });
    const img = document.createElement('img');
    img.src = url;
    img.alt = att.name || '';
    img.loading = 'lazy';
    a.appendChild(img);
    return a;
  }
  // A file opens in-app (text, md, csv, code, PDF; a download for binaries)
  // instead of forcing a browser download — a workspace file in the Files
  // panel, an upload in a preview over the chat. The href (a download) is what
  // a modified click or no JS gets.
  const a = document.createElement('a');
  a.className = 'lv-msg-attach-file';
  const href = att.path
    ? api.workspaceRawUrl({ agent: store.agent, path: att.path, download: true })
    : attachmentHref(att, true);
  if (href) {
    a.href = href;
    a.addEventListener('click', (e) => {
      if (e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
      e.preventDefault();
      previewAttachment(att, false);
    });
  }
  a.title = att.name || att.path || '';
  a.append(...fileCardParts(att));
  return a;
}

/**
 * A queued item's attachments, one line high: up to three image thumbnails,
 * then the rest as one count — so a row never grows past its text.
 * @param {any[]} atts
 * @param {string} names
 */
export function queuedAttachments(atts, names) {
  const wrap = document.createElement('span');
  wrap.className = 'lv-send-queue-atts';
  wrap.title = names;
  wrap.setAttribute('role', 'group');
  wrap.setAttribute('aria-label', t('queue.attachments', { n: atts.length, names }));
  const thumbs = atts.filter((a) => a.kind === 'image' && a.path).slice(0, 3);
  for (const att of thumbs) {
    // Each thumbnail opens its image, as in the tray and the sent message.
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'lv-send-queue-thumb';
    btn.title = att.name || '';
    btn.setAttribute('aria-label', t('composer.openAttachment', { name: att.name || att.path }));
    const img = document.createElement('img');
    img.src = api.workspaceRawUrl({ agent: store.agent, path: att.path });
    img.alt = '';
    btn.append(img);
    btn.addEventListener('click', () => previewAttachment(att, true));
    wrap.append(btn);
  }
  const rest = atts.length - thumbs.length;
  if (rest) {
    const more = document.createElement('span');
    more.className = 'lv-send-queue-more';
    // After thumbnails "+N"; files alone, a file icon (and their count).
    if (thumbs.length) more.textContent = `+${rest}`;
    else more.innerHTML = icon('file-text', { size: 13 }) + (rest > 1 ? String(rest) : '');
    wrap.append(more);
  }
  return wrap;
}

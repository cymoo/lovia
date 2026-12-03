// How an attachment shows and opens: its chip in the composer's tray, its
// view in a sent message, its thumbnail in the queue strip.
import { t } from '../core/i18n.js';
import { store } from '../core/store.js';
import { api } from '../core/api.js';
import { icon } from '../ui/icons.js';
import { openImageLightbox } from '../ui/ui.js';
import { formatBytes } from '../core/util.js';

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

// A file card's insides — icon, name, "EXT · size" — shared by the composer
// tray and the sent message, so a file looks the same before and after send.
function fileCardParts(att) {
  const label = att.name || att.path || '';
  const ic = document.createElement('span');
  ic.className = 'lv-attach-ic';
  ic.innerHTML = icon(att.kind === 'image' ? 'image' : 'file-text', { size: 18 });
  const info = document.createElement('span');
  info.className = 'lv-attach-info';
  const name = document.createElement('span');
  name.className = 'lv-attach-name';
  name.textContent = label;
  const meta = document.createElement('span');
  meta.className = 'lv-attach-meta';
  const ext = /\.([a-z0-9]{1,5})$/i.exec(label)?.[1].toUpperCase();
  meta.textContent = [ext, formatBytes(att.size)].filter(Boolean).join(' · ');
  info.append(name, meta);
  return [ic, info];
}

// A tray item: an image is a thumbnail tile that opens the lightbox, any other
// file a card (name, type, size) that opens in the Files panel — the same
// targets as the sent message's attachments. Remove floats on the corner.
export function makeAttachChip(att, onRemove) {
  const label = att.name || att.path || '';
  const href = att.uploading ? null : attachmentHref(att);
  let image = att.kind === 'image' && !!href;
  const chip = document.createElement('div');
  chip.className =
    'lv-attach-chip' + (image ? ' lv-attach-image' : '') + (att.uploading ? ' lv-uploading' : '');
  chip.title = label;
  const open = document.createElement('button');
  open.type = 'button';
  open.className = 'lv-attach-open';
  open.disabled = !href;
  open.setAttribute('aria-label', t('composer.openAttachment', { name: label }));
  if (image && href) {
    const img = document.createElement('img');
    img.className = 'lv-attach-thumb';
    img.src = href;
    img.alt = '';
    // A format the browser can't draw (HEIC, …) falls back to the file card.
    img.addEventListener('error', () => {
      image = false;
      chip.classList.remove('lv-attach-image');
      img.replaceWith(...fileCardParts(att));
    });
    open.appendChild(img);
  } else {
    open.append(...fileCardParts(att));
  }
  open.addEventListener('click', () => previewAttachment(att, image));
  chip.appendChild(open);
  const rm = document.createElement('button');
  rm.type = 'button';
  rm.className = 'lv-attach-remove';
  rm.setAttribute('aria-label', t('composer.removeAttachment'));
  rm.innerHTML = icon('x', { size: 13 });
  rm.addEventListener('click', onRemove);
  chip.appendChild(rm);
  return chip;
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

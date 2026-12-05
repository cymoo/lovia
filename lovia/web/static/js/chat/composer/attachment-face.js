// attachment-face.js — what an attachment's chip says, as plain functions
// of the attachment. No DOM: chat-attachments.js calls these for the
// composer's tray and the sent message, and so do the unit tests.
import { formatBytes } from '../../core/util.js';

/**
 * An upload { name, mime, kind, size, owner } or a workspace file
 * { path, root, … }, uploading while its bytes are on their way.
 * @typedef {{ name?: string, path?: string, kind?: string, size?: number,
 *   owner?: string, root?: string | null, uploading?: boolean }} Attachment
 */

/** Its name, else its path. @param {Attachment} att */
export function attachmentLabel(att) {
  return att.name || att.path || '';
}

/** "EXT · size", each part when known. @param {Attachment} att */
export function attachmentMeta(att) {
  const ext = /\.([a-z0-9]{1,5})$/i.exec(attachmentLabel(att))?.[1].toUpperCase();
  return [ext, formatBytes(att.size)].filter(Boolean).join(' · ');
}

/**
 * Whether a thumbnail the browser could not draw still counts as broken: only
 * in the tray drawing it failed in. Each drawing tries it again (another file
 * added, one removed), as when every drawing built its chips anew.
 * @param {number | null} failedIn The drawing its thumbnail failed in; null: none.
 * @param {number} drawing The tray's drawing now.
 */
export function thumbBroken(failedIn, drawing) {
  return failedIn === drawing;
}

/**
 * A tray chip: an image with bytes to show is a thumbnail tile, unless the
 * browser could not draw it (`broken`); anything else a file card. Nothing
 * opens while it uploads.
 * @param {Attachment} att
 * @param {string | null} href Where its bytes are served; null while uploading.
 * @param {boolean} broken
 */
export function trayChipFace(att, href, broken) {
  return {
    label: attachmentLabel(att),
    image: att.kind === 'image' && !!href && !broken,
    uploading: !!att.uploading,
    opens: !!href,
  };
}

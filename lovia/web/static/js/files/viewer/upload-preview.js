// A chat's upload, previewed over the chat the way an image opens in the
// lightbox — not in the Files panel, which is the workspace, and an upload is
// not in it. A dialog of its own, in the reader's look, drawn by
// viewer-body-view.js as the panel's viewer draws a file. Read whole (a
// chat's folder has no paged read); past PREVIEW_MAX_BYTES, or not text (a
// NUL early on), it is a download.
import { t } from '../../core/i18n.js';
import { apiError } from '../../core/api.js';
import { normalizeRel } from '../../core/util.js';
import { NO_SORT, nextSort } from './csv.js';
import { drawUploadPreview } from './viewer-body-view.js';
import { NONE, fileKind, fileShown, note } from './viewer-model.js';

const PREVIEW_MAX_BYTES = 2 * 1024 * 1024;

/**
 * A relative reference in an uploaded document names another upload: they
 * sit side by side, one folder, no subfolders — so `diagram.png` is the
 * document's sibling, never a workspace file of that name.
 * @param {string} url The document's own.
 */
function siblingRefs(url) {
  const folder = url.slice(0, url.lastIndexOf('/') + 1);
  return (/** @type {string} */ ref, /** @type {boolean} */ dl) => {
    const sibling = normalizeRel(ref);
    if (!sibling || sibling.includes('/') || ref.startsWith('/')) return null;
    return `${folder}${encodeURIComponent(sibling)}${dl ? '?download=1' : ''}`;
  };
}

/**
 * The upload's text: null when it is too big or not text.
 * @param {string} download
 * @returns {Promise<string | null>}
 */
async function readUpload(download) {
  const res = await fetch(download);
  if (!res.ok) throw await apiError(res);
  if (Number(res.headers.get('content-length')) > PREVIEW_MAX_BYTES) {
    void res.body?.cancel();
    return null;
  }
  const text = await res.text();
  return text.length > PREVIEW_MAX_BYTES || text.slice(0, 1024).includes('\0') ? null : text;
}

/** @param {{ name: string, url: string, download: string }} file */
export async function previewUpload({ name, url, download }) {
  const dialog = document.createElement('dialog');
  dialog.className = 'lv-file-modal';
  dialog.setAttribute('aria-label', name);
  dialog.addEventListener('click', (e) => {
    if (e.target === dialog) dialog.close(); // backdrop click
  });
  dialog.addEventListener('close', () => dialog.remove());

  /** @type {import('./viewer-model.js').Body} */
  let body = NONE;
  let sort = NO_SORT;
  const draw = () =>
    drawUploadPreview(
      dialog,
      { name, download, body: body.kind === 'csv' ? { ...body, sort } : body },
      {
        close: () => dialog.close(),
        sort: (col) => {
          sort = nextSort(sort, col);
          draw();
        },
        loadMore: () => {}, // read whole: nothing more to load
      },
    );
  draw();
  document.body.appendChild(dialog);
  dialog.showModal();

  const kind = fileKind(name);
  if (kind === 'pdf') {
    // The browser's own viewer, sandboxed from the page (as in the panel).
    body = { kind: 'pdf', src: url };
    return draw();
  }
  try {
    const text = await readUpload(download);
    body =
      text === null
        ? note(t('files.binary'), download)
        : fileShown({ kind, raw: false, path: name, name }, text, false, { refUrl: siblingRefs(url) });
  } catch (err) {
    body = note(err?.message || t('files.readFailed'));
  }
  draw();
}

// The composer's attachment tray: what the next message carries, kept per
// chat and across a reload, with the "+" button, paste and drag-drop that
// fill it. The composer's box reads it through the operations below; this
// imports nothing of the box or of chat.js, and tells the box a tray changed
// through the callback given to onTrayChange.
import { t } from '../../core/i18n.js';
import { store } from '../../core/store.js';
import { api } from '../../core/api.js';
import { uploadFailedText } from '../../core/util.js';
import { scopeRoot, workspaceName } from '../../core/workspaces.js';
import { toast } from '../../ui/toast.js';
import { promptEl } from '../chat-dom.js';
import { mintDraftId, restoreDraftId } from '../chat-view-state.js';
import { viewOnly } from '../read-only.js';
import { drawAttachTray } from './chat-attachments.js';
import { chatModelSeesImages } from './model-chip.js';

const composer = /** @type {HTMLFormElement | null} */ (document.getElementById('composer'));

// The send button follows the tray (the composer's updateSendEnabled, once
// onTrayChange hands it over).
/** @type {() => void} */
let updateSendEnabled = () => {};

/** @param {() => void} changed Called whenever what the tray holds, or is still uploading, changed. */
export function onTrayChange(changed) {
  updateSendEnabled = changed;
}

// ---- Attachments -------------------------------------------------------
// The "+" button, paste, and drag-drop upload images/files into the chat's
// attachment folder (POST /api/sessions/{id}/attachments); they ride the next
// send as ChatRequest.attachments, by name. A new chat uploads under an id
// minted here, which its first send then creates the chat with. The Files
// panel's "attach" adds a workspace file by path instead. Gated on the agent
// having a workspace — the same switch as the Files panel. Mid-run they ride
// a queued message (a run of its own) or a steer (InjectRequest.attachments).
// Uploads { name, mime, kind, size, owner }, workspace files { path, root, … }
// (+ uploading?).
let _pendingAttachments = [];
// The trays of the chats left with something in them, by chat id ('new' for
// the new-chat draft): an upload can only go with its own chat's messages.
const _trays = new Map();
let _trayKey = 'new';
// The id the new chat's uploads go under is draftId (chat-view-state.js).

// Each tray outlives a reload, apart from the text draft: a slash command
// clears the text and keeps the tray. One localStorage slot per chat ('new'
// for the new chat's), written on every change; an upload still in flight
// is lost with the page.
export const TRAY_PREFIX = 'lovia-tray:';

/** Write the trays this page holds, dropping the empty ones' slots. */
function saveTrays() {
  try {
    for (const [key, tray] of [[_trayKey, _pendingAttachments], ..._trays]) {
      const items = tray.filter((/** @type {any} */ a) => !a.uploading);
      if (items.length) {
        localStorage.setItem(TRAY_PREFIX + key, JSON.stringify({ items, ts: Date.now() }));
      } else {
        localStorage.removeItem(TRAY_PREFIX + key);
      }
    }
  } catch { /* storage unavailable: a tray lasts as long as the page */ }
}

/** @param {string} key */
export function dropStoredTray(key) {
  try {
    localStorage.removeItem(TRAY_PREFIX + key);
  } catch { /* ignore */ }
}

/**
 * The tray `key` held before the page loaded. The new chat's names the id
 * its uploads went under, which its first send must create it with. Each
 * upload is checked: the server sweeps a new chat's after a day unclaimed.
 * @param {string} key
 * @returns {any[]}
 */
function restoreTray(key) {
  /** @type {any[]} */
  let items = [];
  try {
    const kept = JSON.parse(localStorage.getItem(TRAY_PREFIX + key) || 'null')?.items;
    if (Array.isArray(kept)) items = kept;
  } catch { /* corrupt or unavailable: an empty tray */ }
  if (key === 'new') restoreDraftId(items.find((a) => a.owner)?.owner ?? null);
  void dropSwept(items);
  return items;
}

/** Take out of the trays the restored uploads the server no longer has. */
async function dropSwept(/** @type {any[]} */ items) {
  const uploads = items.filter((a) => a.owner);
  const there = await Promise.all(uploads.map((a) => api.attachmentExists(a.owner, a.name)));
  const gone = uploads.filter((_, i) => !there[i]);
  if (!gone.length) return;
  gone.forEach(forgetChip);
  renderAttachTray();
  updateSendEnabled();
}

/** The chat an upload made now belongs to. */
export function attachOwner() {
  if (store.sessionId) return store.sessionId;
  return mintDraftId();
}

/** The chat on screen changed: put its tray in the composer, keep the last one's. */
export function swapTray() {
  const key = store.sessionId || 'new';
  if (key === _trayKey) return;
  if (_pendingAttachments.length) _trays.set(_trayKey, _pendingAttachments);
  else _trays.delete(_trayKey);
  _pendingAttachments = _trays.get(key) || restoreTray(key);
  _trays.delete(key);
  _trayKey = key;
  renderAttachTray();
  updateSendEnabled();
}

/**
 * The tray on screen is chat `id`'s from now on (its run was admitted): kept
 * under that id, not shelved as another chat's at the next swap.
 * @param {string} id
 */
export function rekeyTray(id) {
  _trayKey = id;
  saveTrays();
}

/**
 * Chat `id` was deleted, its uploads with it: its tray goes, the one on
 * screen too.
 * @param {string} id
 */
export function dropTray(id) {
  _trays.delete(id);
  if (_trayKey === id) _pendingAttachments = [];
  dropStoredTray(id);
}

/** Every chat was deleted: only the new chat's tray is kept in hand. */
export function dropOtherTrays() {
  for (const key of [..._trays.keys()]) if (key !== 'new') _trays.delete(key);
}

/** @param {any[]} items What the tray on screen holds now; the caller draws it (renderAttachTray). */
export function setTray(items) {
  _pendingAttachments = items;
}

/** @returns {boolean} Nothing attached, not even an upload in flight. */
export function trayEmpty() {
  return !_pendingAttachments.length;
}

/** Whether any tray still holds `chip` (the user may have removed it). */
function heldChip(chip) {
  return [_pendingAttachments, ..._trays.values()].some((tray) => tray.includes(chip));
}

/** Take `chip` out of whichever tray holds it (an upload may end after a switch). */
function forgetChip(chip) {
  for (const tray of [_pendingAttachments, ..._trays.values()]) {
    const i = tray.indexOf(chip);
    if (i >= 0) tray.splice(i, 1);
  }
}

// Whether the agent takes attachments at all: any file with a workspace (its
// tools read them), images alone with a model that sees them and no workspace
// — the model the chat picked, if it picked one.
function attachEnabled() {
  if (viewOnly()) return false;
  const agent = store.agents.find((a) => a.name === store.agent);
  return !!(agent?.workspace || (chatModelSeesImages() ?? agent?.vision));
}

// Whether it takes files besides images: only a workspace has tools to read them.
function filesAllowed() {
  return !!store.agents.find((a) => a.name === store.agent)?.workspace;
}

// The images a model takes inline (lovia/web/media.py MODEL_IMAGE_MIME).
const MODEL_IMAGE_RE = /\.(png|jpe?g|gif|webp)$/i;
const MODEL_IMAGE_ACCEPT = 'image/png,image/jpeg,image/gif,image/webp';
/** @type {HTMLInputElement | null} */
let _attachInput = null;

// Past this size a paste stops being a message and starts being a document.
const PASTE_ATTACH_CHARS = 4000;
const PASTE_ATTACH_LINES = 60;

function pastedTextFile(text) {
  const d = new Date();
  const pad = (n) => String(n).padStart(2, '0');
  const stamp =
    `${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}` +
    `-${pad(d.getHours())}${pad(d.getMinutes())}${pad(d.getSeconds())}`;
  return new File([text], `pasted-${stamp}.txt`, { type: 'text/plain' });
}

export function pendingReady() {
  return _pendingAttachments.filter((a) => !a.uploading && (a.path || a.owner));
}

/** What ChatRequest.attachments carries for the tray's chips: an upload by name. */
export function attachmentPayload(/** @type {any[]} */ attachments) {
  return attachments.map((a) =>
    a.path
      ? { path: a.path, mime: a.mime, kind: a.kind, name: a.name }
      : { name: a.name, mime: a.mime, kind: a.kind },
  );
}

// An upload still in flight holds Send: sending without it would drop it.
export function uploading() {
  return _pendingAttachments.some((a) => a.uploading);
}

/**
 * The chat on screen now works in `root`: attachments saved in another
 * folder can't go with its messages (the server would drop them), so they
 * leave the tray — saying where the files are. `undefined`: not known yet.
 * @param {string | null | undefined} root
 */
function dropStrayAttachments(root) {
  if (root === undefined) return;
  const stray = _pendingAttachments.filter((a) => a.root !== undefined && a.root !== root);
  if (!stray.length) return;
  _pendingAttachments = _pendingAttachments.filter((a) => !stray.includes(a));
  renderAttachTray();
  updateSendEnabled();
  toast(t('ws.attachmentsLeft', { n: stray.length, name: workspaceName(stray[0].root) }));
}

// The attach button and picker follow the agent and the chat's model. They
// never touch a tray: these checks run mid-switch, before the chat on
// screen's agent or model is known, and a draft must not be lost to that.
// What the chat can't take is left out when it sends (sendableAttachments).
export function syncAttachButton() {
  const btn = /** @type {HTMLButtonElement | null} */ (document.getElementById('attach'));
  if (!btn) return;
  const ok = attachEnabled();
  btn.hidden = !ok;
  btn.disabled = !ok;
  if (_attachInput) _attachInput.accept = filesAllowed() ? '' : MODEL_IMAGE_ACCEPT;
}

/**
 * The ready chips this send carries: what the agent takes now — nothing
 * when it takes no attachments, images alone without a workspace. The rest
 * stays out, said so once (`say`), instead of the server dropping it.
 */
export function sendableAttachments(say = true) {
  const ready = pendingReady();
  const enabled = attachEnabled();
  const files = filesAllowed();
  const takes = (/** @type {any} */ a) =>
    enabled && (files || (!a.path && MODEL_IMAGE_RE.test(a.name || '')));
  const sendable = ready.filter(takes);
  if (say && sendable.length < ready.length) {
    toast(t(enabled ? 'composer.imagesOnly' : 'composer.attachNoWorkspace'), {
      type: 'error',
    });
  }
  return sendable;
}

// Every change to a tray draws it: saved here too.
export function renderAttachTray() {
  saveTrays();
  // A workspace file attached from the panel lives in the draft's directory:
  // the workspace chip locks on it. Uploads live with the chat, anywhere.
  store.emit('draft-attachments', _pendingAttachments.filter((a) => a.path).length);
  const tray = document.getElementById('attach-tray');
  if (!tray) return;
  drawAttachTray(tray, _pendingAttachments, (i) => {
    _pendingAttachments.splice(i, 1);
    renderAttachTray();
    updateSendEnabled();
  });
}

async function uploadFiles(files) {
  if (!attachEnabled()) {
    toast(t('composer.attachNoWorkspace'), { type: 'error' });
    return;
  }
  if (!filesAllowed()) {
    // No workspace: images its model sees, nothing it would need tools to read.
    const images = files.filter((f) => MODEL_IMAGE_RE.test(f.name));
    if (images.length < files.length) toast(t('composer.imagesOnly'), { type: 'error' });
    files = images;
    if (!files.length) return;
  }
  // The whole batch belongs to the chat it was picked in: its chips go in that
  // tray now, before the first await — a switch meanwhile carries the tray
  // away with all of them, and the uploads keep the chat and agent they had.
  const owner = attachOwner();
  const agent = store.agent;
  const chips = [...files].map((file) => ({
    file,
    chip: {
      uploading: true,
      name: file.name,
      kind: file.type?.startsWith('image/') ? 'image' : 'file',
      owner,
    },
  }));
  _pendingAttachments.push(...chips.map((c) => c.chip));
  renderAttachTray();
  updateSendEnabled(); // Send waits for them
  for (const { file, chip } of chips) {
    if (!heldChip(chip)) continue; // removed before its turn
    try {
      Object.assign(chip, await api.uploadAttachment(owner, file, { agent }), {
        uploading: false,
      });
    } catch (err) {
      forgetChip(chip);
      toast(uploadFailedText(file.name, err), { type: 'error' });
    }
    renderAttachTray();
    updateSendEnabled();
  }
}

/**
 * The tray the chat on screen held before the page loaded (unless a switch
 * came first and brought the chat's); once, where the composer's init did.
 */
export function restoreBootTray() {
  if (!_pendingAttachments.length) {
    _pendingAttachments = restoreTray(_trayKey);
    renderAttachTray();
    updateSendEnabled();
  }
}

/** Wire the picker, paste and drag-drop, and what the attach button follows; once, where the composer's init did. */
export function initComposerAttachments() {
  // Attachments: "+" opens a hidden picker; paste and drag-drop also upload.
  const attachInput = document.createElement('input');
  attachInput.type = 'file';
  attachInput.multiple = true;
  attachInput.style.display = 'none';
  document.body.appendChild(attachInput);
  _attachInput = attachInput;
  syncAttachButton(); // the picker's accept follows the agent from the start
  attachInput.addEventListener('change', () => {
    if (attachInput.files?.length) uploadFiles([...attachInput.files]);
    attachInput.value = ''; // let the same file be picked again
  });
  document.getElementById('attach')?.addEventListener('click', () => {
    if (attachEnabled()) attachInput.click();
  });
  promptEl?.addEventListener('paste', (e) => {
    if (!attachEnabled()) return;
    const files = [...(e.clipboardData?.files || [])];
    if (files.length) {
      e.preventDefault();
      uploadFiles(files);
      return;
    }
    // A paste the size of a document would drown the composer — hand it to
    // the attachment pipeline as a text file instead (the agent reads it from
    // the workspace), leaving whatever was already typed intact.
    const text = e.clipboardData?.getData('text/plain') ?? '';
    if (
      filesAllowed() &&
      (text.length > PASTE_ATTACH_CHARS || text.split('\n').length > PASTE_ATTACH_LINES)
    ) {
      e.preventDefault();
      uploadFiles([pastedTextFile(text)]);
    }
  });
  if (composer) {
    composer.addEventListener('dragover', (e) => {
      if (!attachEnabled()) return;
      if (![...(e.dataTransfer?.types || [])].includes('Files')) return;
      e.preventDefault();
      composer.classList.add('lv-drag-over');
    });
    composer.addEventListener('dragleave', (e) => {
      if (!composer.contains(/** @type {Node} */ (e.relatedTarget))) composer.classList.remove('lv-drag-over');
    });
    composer.addEventListener('drop', (e) => {
      composer.classList.remove('lv-drag-over');
      if (!attachEnabled()) return;
      const files = [...(e.dataTransfer?.files || [])];
      if (files.length) {
        e.preventDefault();
        uploadFiles(files);
      }
    });
  }
  store.on('agents-loaded', syncAttachButton);
  store.on('agent-changed', syncAttachButton);
  store.on('chat-model-changed', syncAttachButton); // its model may see, or not
  store.on('config-loaded', syncAttachButton); // the models' answers arrive late
  store.on('workspace-scope-changed', dropStrayAttachments);
  syncAttachButton();

  // Files panel → composer: reference an existing workspace file on the next
  // message. No upload — the file is already under the workspace root; the
  // server re-derives kind/mime from the file on disk anyway.
  store.on('attach-workspace-file', ({ path, name, kind }) => {
    if (!attachEnabled()) return;
    if (!_pendingAttachments.some((a) => a.path === path)) {
      // In the folder the panel shows: it can only go with a message there.
      _pendingAttachments.push({
        path,
        name,
        kind,
        mime: 'application/octet-stream',
        root: scopeRoot(),
      });
      renderAttachTray();
      updateSendEnabled();
    }
    promptEl?.focus();
  });
}

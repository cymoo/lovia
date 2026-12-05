// project-mcp.js — a chat's project and its MCP servers, from the composer:
// a line over it while servers the project's own .mcp.json names wait to be
// confirmed. It opens Settings → MCP on that project, where
// the servers are listed and switched (mcp-config.js).
//
// Nothing waits on an answer — the chat runs without a server that isn't
// on — and a change applies from the next run (lovia/web/project_mcp.py).
import { render } from '../../vendor/preact.js';
import { api } from '../core/api.js';
import { store } from '../core/store.js';
import { t } from '../core/i18n.js';
import { glyph } from '../ui/glyph.js';
import { html } from '../ui/preact-html.js';
import { draftWorkspaceRoot } from '../core/workspaces.js';
import { pendingText, undecidedCount } from './mcp-pane.js';

/** @typedef {import('./mcp-pane.js').Listing} Listing */

/** The open chat's project. @type {Listing | null} */
let _listing = null;
let _asked = 0; // bumped per request: a slower, older answer is dropped

/** Whose project: the open chat's, or the directory a draft opens in. */
function chatScope() {
  return store.sessionId ? { session_id: store.sessionId } : { root: draftWorkspaceRoot() };
}

/** Settings → MCP, on the project `listing` is of — or on every project's. */
async function openSettingsOn(/** @type {Listing} */ listing) {
  const { openSettings } = await import('./settings.js');
  openSettings('mcp', listing.project ? { root: listing.project } : {});
}

async function refresh() {
  // Not configured yet: no agent, so no project to ask about.
  if (!store.canConfigure || !store.configured) return;
  const mine = ++_asked;
  let listing = null;
  try {
    listing = await api.getProjectMcp(chatScope());
  } catch {
    /* no project to ask about (a refused directory, say): nothing to show */
  }
  if (mine !== _asked) return;
  _listing = listing;
  renderNote();
}

let _queued = false;
/**
 * One refresh for every reason given in the same turn: a switch to a chat in
 * another folder changes both the chat and the folder.
 */
function queueRefresh() {
  if (_queued) return;
  _queued = true;
  queueMicrotask(() => {
    _queued = false;
    void refresh();
  });
}

function renderNote() {
  const note = document.getElementById('mcp-pending');
  if (!note) return;
  const n = undecidedCount(_listing);
  // The note's own attributes are the page's (index.html): Preact draws what is inside it.
  note.hidden = n === 0;
  render(n ? html`<${Note} n=${n} listing=${_listing} />` : null, note);
}

/** @param {{ n: number, listing: Listing }} props */
function Note({ n, listing }) {
  return html`
    ${glyph('server', 15)}
    <span class="lv-composer-note-text">${pendingText(n, t)}</span>
    <button
      type="button"
      class="lv-btn lv-btn-ghost lv-btn-sm"
      onClick=${() => void openSettingsOn(listing)}
    >
      ${t('pmcp.review')}
    </button>
  `;
}

export function initProjectMcp() {
  // Another chat is open (the file may have changed since the last one, in
  // the same directory), the chat's directory changed, a run that may have
  // edited the file ended, or Settings switched a server.
  store.on('session-id', queueRefresh);
  store.on('workspace-scope-changed', queueRefresh);
  store.on('run-end', queueRefresh);
  store.on('project-mcp-changed', queueRefresh);
  refresh();
}

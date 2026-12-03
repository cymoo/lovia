// mcp-config.js — Settings → MCP: the servers chats connect to, once per
// message. A list (each server's last connection, an on/off switch, test,
// edit, delete) ⇄ a JSON editor that takes the mcpServers document other
// MCP clients use. Secrets never reach the page: env and header values
// arrive masked, and a mask sent back unchanged keeps what the server
// stored (lovia/web/config/mcp.py). Drawn by mcp-pane-view.js; what it
// decides is mcp-pane.js's.
//
// Two scopes, one list: "All projects" switches a server for every chat;
// "One project" shows the same servers as that project has them — a switch
// there is the project's alone — above the ones the project's own
// .mcp.json names. Those run only once turned on here, for the entry as
// written: the file arrives with the repository and names commands to run
// (lovia/web/project_mcp.py). A server added in a project's scope is saved
// like any other, off everywhere but there.
import { startPick } from './mcp-pane.js';
import { buildMcpPane } from './mcp-pane-view.js';
import { scopeRoot, workspaceChoices, workspacesOn } from '../core/workspaces.js';

/**
 * The MCP page of one Settings dialog. Its scope lives here, so it
 * survives a visit to another tab.
 * @param {{ root?: string }} [start] Open on this directory's project.
 * @returns {() => { node: HTMLElement, dispose: () => void }} Builds the page.
 */
export function mcpPane(start = {}) {
  // Without directories the server has the one its agent works in: no root
  // to send, and the listing names it.
  const projects = workspacesOn()
    ? workspaceChoices()
        .filter((w) => w.kind !== 'general')
        .map((w) => ({ root: /** @type {string | undefined} */ (w.root) }))
    : [{ root: undefined }];
  // A directory that isn't listed (a chat's, opened from it) is still one.
  if (start.root && workspacesOn() && !projects.some((p) => p.root === start.root)) {
    projects.push({ root: start.root });
  }
  const pick = startPick(projects, start.root, scopeRoot());
  return () => buildMcpPane(pick, projects);
}

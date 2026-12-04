// memory.js — Settings › Memory: what an agent remembers, editable. Drawn
// by memory-pane-view.js; what it decides is memory-pane.js's.
//
// The Memory plugin's Notes are a small always-in-context fact list, stored as
// "- fact" markdown lines. The page shows that body verbatim and saves a
// wholesale replacement; the server re-applies the plugin's own normalization
// (bullets only, dedup), so the meter warns *before* saving when a line would
// be dropped. Settings offers the page only when some agent carries the plugin
// (AgentInfo.memory).
//
// Settings is global, so the page follows no chat: an explicit pick names the
// scope it edits, "About me" (everywhere) or one project's (a Memory split by
// project, AgentInfo.memory_projects), starting at the open chat's directory.
// Whether a directory is a project is the server's call (General answers
// 400), so the page doesn't repeat that rule. The Notes are the selected
// agent's — no agent pick: `lovia web` shares one Memory among its agents,
// where a pick would offer the same notes under every name.
import { store } from '../core/store.js';
import { scopeRoot, workspaceChoices, workspaceName, workspacesOn } from '../core/workspaces.js';
import { startPick } from './memory-pane.js';
import { buildMemoryPane } from './memory-pane-view.js';

/** The agent whose memory the page edits: the selected one, else the first with any. */
function memoryAgent() {
  const withMemory = store.agents.filter((a) => a.memory);
  return withMemory.find((a) => a.name === store.agent) ?? withMemory[0];
}

/** Whether Settings offers the Memory page. */
export function hasMemory() {
  return !!memoryAgent();
}

/**
 * The directories whose project memory may be picked: the list's, less
 * General. A server without directories has the one its agents work in —
 * no root to send, and its name comes back with the notes.
 * @returns {import('./memory-pane.js').Project[]}
 */
function projectChoices() {
  if (!workspacesOn()) return [{ root: undefined, name: '' }];
  return workspaceChoices()
    .filter((w) => w.kind !== 'general')
    .map((w) => ({ root: w.root, name: workspaceName(w.root) }));
}

/**
 * The Memory page of one Settings dialog. Its pick and unsaved edits live
 * here, so they survive a visit to another tab.
 * @param {{ root?: string }} [start] Open on this directory's project memory.
 * @returns {() => { node: HTMLElement, dispose: () => void }} Builds the page.
 */
export function memoryPane(start = {}) {
  const agent = memoryAgent();
  const projects = agent?.memory_projects ? projectChoices() : [];
  const pick = startPick(projects, start.root, scopeRoot());
  /** @type {Map<string, import('./memory-pane.js').LayerState>} loaded Notes, by scope */
  const layers = new Map();
  return () => buildMemoryPane({ agent: agent?.name ?? '', pick, layers, projects });
}

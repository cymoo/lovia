// composer-chips.js — what the composer's agent chip (agent-chip.js) and
// permission-mode chip (workspace-mode.js) show, as plain functions of what
// those modules know. No DOM, no store: they call these, and so do the unit
// tests. menu-chip-view.js draws the result.
import { modeFace } from '../../core/modes.js';

/**
 * @typedef {import('./menu-chip-view.js').MenuItem} MenuItem
 * @typedef {(key: string, vars?: Record<string, unknown>) => string} Translate
 */

/**
 * The agent the latest chat in `root` used (any root: null or undefined),
 * while it is still served.
 * @param {any[]} sessions
 * @param {(name: string | null | undefined) => unknown} served
 * @param {string | null | undefined} root
 * @returns {string | null}
 */
export function latestAgent(sessions, served, root) {
  let best = null;
  for (const s of sessions) {
    if (root != null && s.workspace_root !== root) continue;
    if (!served(s.agent)) continue;
    if (!best || (s.updated_at ?? 0) > (best.updated_at ?? 0)) best = s;
  }
  return best?.agent ?? null;
}

/**
 * The agent chip: hidden with one agent served; an open chat's only names
 * its own (`fixed`).
 * @param {number} served How many agents the server serves.
 * @param {string | null} agent
 * @param {boolean} fixed
 * @param {Translate} t
 */
export function agentChipFace(served, agent, fixed, t) {
  const name = agent ?? '';
  return {
    hidden: served < 2,
    fixed,
    label: name,
    title: t(fixed ? 'agent.chipFixed' : 'agent.chipTitle', { name }),
  };
}

/**
 * The agent menu's rows: each agent with what it runs on, and how.
 * @param {any[]} agents
 * @param {string | null} current
 * @param {(mode: string) => string} modeName
 * @returns {MenuItem[]}
 */
export function agentMenuItems(agents, current, modeName) {
  return agents.map((a) => ({
    key: a.name,
    name: a.name,
    hint: [a.model, a.mode && modeName(a.mode)].filter(Boolean).join(' · ') || null,
    on: a.name === current,
  }));
}

/**
 * The mode chip: the mode a chat runs in (`runs`), and why when that is not
 * the one it stores (capped by what the server offers). Hidden while an open
 * chat's mode is not known yet.
 * @param {string | null | undefined} stored undefined: not known yet.
 * @param {string | null} runs
 * @param {boolean} open Whether a chat (not the new one) is open.
 * @param {(mode: string | null | undefined) => string} name
 * @param {Translate} t
 */
export function modeChipFace(stored, runs, open, name, t) {
  return {
    hidden: stored === undefined && open,
    label: name(runs),
    title:
      stored && runs !== stored
        ? t('mode.capped', { mode: name(stored), runs: name(runs) })
        : t('mode.chipTitle', { mode: name(runs) }),
  };
}

/**
 * The mode menu's rows, each with what it lets the agent do.
 * @param {string[]} modes
 * @param {string | null} current
 * @param {(mode: string) => string} name
 * @param {(mode: string) => string} icon
 * @param {Translate} t
 * @returns {MenuItem[]}
 */
export function modeMenuItems(modes, current, name, icon, t) {
  return modes.map((mode) => ({
    key: mode,
    name: name(mode),
    label: name(mode),
    icon: icon(mode),
    hint: t(modeFace(mode).hint),
    on: mode === current,
  }));
}

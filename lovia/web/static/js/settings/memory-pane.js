// What Settings → Memory decides (drawn by memory-pane-view.js): which
// scope a pick names, where the page starts, and what the meter says.

/**
 * @typedef {{ content: string, budget: number, scope_key?: string | null }} Notes
 * @typedef {{ where: import('../core/api.js').MemoryLayer, saved: string, draft: string, budget: number }} LayerState
 * @typedef {{ layer: 'user' | 'project', root: string | undefined }} Pick
 * @typedef {{ root: string | undefined, name: string }} Project
 */

/** The lines a save drops: those that aren't `- ` bullets. @param {string} content */
export const droppedLines = (content) =>
  content.split('\n').filter((l) => l.trim() && !l.trim().startsWith('- ')).length;

/** @param {import('../core/api.js').MemoryLayer} where @param {Notes} data @returns {LayerState} */
export const layerState = (where, data) => ({
  where,
  saved: data.content,
  draft: data.content,
  budget: data.budget,
});

/** @param {string} agent @param {Pick} pick @returns {import('../core/api.js').MemoryLayer} */
export const whereOf = (agent, pick) =>
  pick.layer === 'user'
    ? { agent }
    : { agent, layer: 'project', ...(pick.root ? { root: pick.root } : {}) };

/**
 * Where the page starts: a project's memory when it was opened on one (and
 * there are projects), else About me; the project picked is that one, else
 * the open chat's, else the first.
 * @param {Project[]} projects @param {string | undefined} start @param {string | undefined} here
 * @returns {Pick}
 */
export function startPick(projects, start, here) {
  const at = start ?? here;
  return {
    layer: start && projects.length ? 'project' : 'user',
    root: (projects.find((p) => p.root === at) ?? projects[0])?.root,
  };
}

/**
 * The meter under the notes: what they use of their budget, and the lines a
 * save would drop; a warning when any would be, or when over budget.
 * @param {string} text @param {number} budget
 * @param {(key: string, vars?: Record<string, unknown>) => string} t
 */
export function meterOf(text, budget, t) {
  const used = text.length;
  const dropped = droppedLines(text);
  const bits = [t('memory.chars', { used: used.toLocaleString(), budget: budget.toLocaleString() })];
  if (dropped) bits.push(t('memory.dropped', { n: dropped }));
  return { text: bits.join(' · '), warn: dropped > 0 || used > budget };
}

// What Settings → Skills decides (drawn by skills-pane-view.js): what a
// directory's row says, and the list a change saves.

/**
 * `kind`: "default" | "custom" | "builtin" (lovia's own, after those) |
 * "extension" (one an extension ships, last; `extension_id` names it).
 * @typedef {{ path: string, kind: string, exists: boolean, refused: boolean,
 *   extension_id?: string | null,
 *   skills: { name: string, description: string, shadowed: boolean }[],
 *   problems: { dir: string, error: string }[] }} SkillRoot
 */

/**
 * Whether lovia or an extension ships the directory, rather than the list
 * naming it. @param {SkillRoot} root
 */
export const isShipped = (root) => root.kind === 'builtin' || root.kind === 'extension';

/**
 * The line under a directory: missing, refused, empty, or what it holds.
 * @param {SkillRoot} root
 * @param {(key: string, vars?: Record<string, string>) => string} t
 */
export function rootMeta(root, t) {
  if (!root.exists) return t('cfg.skillsMissing');
  if (root.refused) return t('cfg.skillsRefused');
  if (!root.skills.length && !root.problems.length) return t('cfg.skillsEmpty');
  const parts = [t('cfg.skillsCount', { n: String(root.skills.length) })];
  if (root.problems.length) parts.push(t('cfg.skillsProblems', { n: String(root.problems.length) }));
  return parts.join(' · ');
}

/** The list without `path`. @param {string[]} dirs @param {string} path */
export const withoutDir = (dirs, path) => dirs.filter((d) => d !== path);

/**
 * The list with what was typed added last; null when nothing was typed.
 * @param {string[]} dirs @param {string} typed
 */
export function withDir(dirs, typed) {
  const value = typed.trim();
  return value ? [...dirs, value] : null;
}

/**
 * The list with the conventional directories back, or null when none is
 * missing: they come first (their conventional precedence), the custom ones
 * keep their order.
 * @param {string[]} defaults @param {string[]} dirs
 */
export function restoredDirs(defaults, dirs) {
  if (defaults.every((d) => dirs.includes(d))) return null;
  return [...defaults, ...dirs.filter((d) => !defaults.includes(d))];
}

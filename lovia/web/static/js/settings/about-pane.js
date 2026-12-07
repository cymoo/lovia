// What Settings → About says (drawn by about-pane-view.js).

/**
 * About's rows before the link to the docs, `[label, value]`: the version
 * and — where Settings edits the config — where the server keeps it, and the
 * rest worth backing up.
 * @param {{ version?: string } | null | undefined} info /api/info's answer.
 * @param {boolean} configure Whether Settings edits the server's config.
 * @param {any} config The config as loaded; null before it is.
 * @param {(key: string, vars?: Record<string, string>) => string} t
 * @returns {[string, string][]}
 */
export function aboutRows(info, configure, config, t) {
  /** @type {[string, string][]} */
  const rows = [[t('cfg.aboutVersion'), info?.version || '—']];
  if (!configure) return rows;
  const scope = config?.scope;
  const file = scope
    ? `${scope.label}${scope.exists ? '' : ` ${t('cfg.scopeUnsaved')}`}`
    : '.lovia/config.json';
  rows.push([t('cfg.aboutConfig'), file]);
  if (scope?.history) rows.push([t('cfg.aboutHistory'), scope.history]);
  if (scope?.memory && config?.assistant?.memory) rows.push([t('cfg.aboutMemory'), scope.memory]);
  return rows;
}

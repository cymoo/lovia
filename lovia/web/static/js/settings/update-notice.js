// When the sidebar tags Settings with "new version" (drawn by
// update-notice-view.js).
//
// /api/info's `update` names a newer lovia (the `lovia web` CLI only). The tag
// shows until Settings → About has shown that version once; a later release
// shows it again. About's own note always says what is out.

export const SEEN_KEY = 'lovia-update-seen';
/** How often a tab coming back to the front asks /api/info again. */
export const REREAD_EVERY = 30 * 60 * 1000;

/**
 * @param {{ latest?: string } | null | undefined} update /api/info's `update`.
 * @param {string | null} seen The version About last showed.
 */
export function tagShown(update, seen) {
  return !!update?.latest && update.latest !== seen;
}

/**
 * @param {number} now
 * @param {number} lastRead When /api/info was last asked.
 */
export function rereadDue(now, lastRead) {
  return now - lastRead >= REREAD_EVERY;
}

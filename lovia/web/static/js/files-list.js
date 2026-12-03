// What the Files panel's list side shows, decided from its state. No DOM:
// files-head-view.js draws the result, files.js keeps the state and asks the
// server; the unit tests call these.

/**
 * A listing entry, as the server sends it (workspace files or changes).
 * @typedef {{ path: string, is_dir: boolean, size?: number | null, mtime?: number | null,
 *   symlink_target?: string | null, status?: string | null, old_path?: string | null,
 *   touched?: boolean, added?: number | null, removed?: number | null }} Entry
 */

/**
 * The Changes tab's "+12 −3": the lines this chat's own files changed.
 * @param {Iterable<Entry>} files The change map.
 * @param {(path: string) => boolean} own Asked for by the chat on screen: a
 *   list asked for by the last one is not.
 */
export function changeStat(files, own) {
  let added = 0;
  let removed = 0;
  for (const f of files) {
    if (!f.touched || !own(f.path)) continue;
    added += f.added || 0;
    removed += f.removed || 0;
  }
  return { added, removed };
}

/** The Files button's count. @param {number} n */
export const badgeText = (n) => (n ? (n > 9 ? '9+' : String(n)) : null);

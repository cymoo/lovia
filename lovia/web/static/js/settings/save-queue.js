// How a Settings pane saves what is picked as it is picked: one save at a
// time, in the order made, so the last pick is the one the server keeps.

/**
 * A queue of saves. A save that throws is said at once (`failed`); the
 * pane is put back as the server holds it only once no save is left on its
 * way (`refresh`, then `redraw`), so a pick queued behind a refused one is
 * drawn as saved rather than as before it. A save queued while `refresh`
 * runs defers the redraw to its own end.
 * @param {{ failed: (err: unknown) => void, refresh: () => Promise<unknown>,
 *   redraw: () => void }} hooks
 * @returns {(save: () => Promise<unknown>) => Promise<void>} Queues `save`;
 *   settles once it has run (and the redraw it leads to, if any).
 */
export function saveQueue({ failed, refresh, redraw }) {
  let tail = Promise.resolve();
  let waiting = 0;
  let stale = false;
  return (save) => {
    waiting++;
    tail = tail.then(async () => {
      try {
        await save();
      } catch (err) {
        stale = true;
        failed(err);
      }
      if (--waiting || !stale) return;
      stale = false;
      await refresh().catch(() => {});
      if (waiting) stale = true;
      else redraw();
    });
    return tail;
  };
}

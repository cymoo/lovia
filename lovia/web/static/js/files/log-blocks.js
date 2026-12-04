// A log as log-view.js shows it: its lines in blocks of up to a hundred (a
// block off screen stays out of layout), the newest lines only, a note of
// what was left out, and gaps between pages. Pure: what a line says is
// log-text.js's, the drawing log-view.js's.
import { t } from '../core/i18n.js';
import { createLogText } from './log-text.js';

// Blocks grow to this many lines and are dropped whole from the top.
const BLOCK_LINES = 100;

/**
 * @typedef {object} LogBlock
 * @property {number} id
 * @property {'lines' | 'gap'} kind A gap says how much is missing between two pages.
 * @property {string} text Its lines, each ending with its newline; a gap's note.
 * @property {number} lines
 */

/**
 * @typedef {object} LogShown
 * @property {LogBlock[]} blocks
 * @property {string} tail The unfinished last line, as it looks now.
 * @property {string} note What was left out ('' for nothing).
 * @property {number} appends How many chunks came: the view follows the end on each.
 */

/**
 * @param {{ maxLines?: number }} [opts]
 */
export function createLogBlocks({ maxLines = 5000 } = {}) {
  const lineText = createLogText();
  /** @type {(LogBlock & { sealed?: boolean })[]} */
  let blocks = [];
  let ids = 0;
  let total = 0;
  let tail = '';
  let omitted = 0; // characters dropped before the first one shown
  let trimmed = false; // lines dropped here, to keep to maxLines
  let appends = 0;

  /** @param {string[]} lines */
  function addLines(lines) {
    for (let i = 0; i < lines.length; ) {
      let block = blocks[blocks.length - 1];
      if (!block || block.sealed || block.lines >= BLOCK_LINES) {
        block = { id: ++ids, kind: 'lines', text: '', lines: 0 };
        blocks.push(block);
      }
      const part = lines.slice(i, i + BLOCK_LINES - block.lines);
      // Each line ends with its newline, so an empty one has a height too.
      block.text += `${part.join('\n')}\n`;
      block.lines += part.length;
      i += part.length;
      total += part.length;
    }
  }

  /** Keep to maxLines shown, the tail counted: whole blocks go from the top,
   * then the first one's first lines. */
  function trim() {
    const keep = maxLines - (tail ? 1 : 0);
    while (blocks.length > 1 && total - blocks[0].lines >= keep) {
      total -= blocks[0].lines;
      blocks.shift();
      trimmed = true;
    }
    const first = blocks[0];
    if (total <= keep || !first) return;
    let cut = 0;
    for (let n = total - keep; n > 0; n--) cut = first.text.indexOf('\n', cut) + 1;
    first.text = first.text.slice(cut);
    first.lines -= total - keep;
    total = keep;
    trimmed = true;
  }

  return {
    /** @param {string} chunk */
    append(chunk) {
      const out = lineText.feed(chunk);
      addLines(out.lines);
      tail = out.tail;
      trim();
      appends++;
    },
    /** `n` characters are missing here: at the start, or between two pages. */
    gap(/** @type {number} */ n) {
      if (!total && !tail) {
        omitted += n;
        return;
      }
      addLines(lineText.feed('\n').lines);
      tail = '';
      const note = t('log.gap', { n: n.toLocaleString() });
      blocks.push({ id: ++ids, kind: 'gap', text: note, lines: 0, sealed: true });
      trim();
    },
    /** @returns {LogShown} */
    shown() {
      const parts = [];
      if (omitted) parts.push(t('log.omitted', { n: omitted.toLocaleString() }));
      if (trimmed) parts.push(t('log.trimmed', { n: maxLines.toLocaleString() }));
      return {
        blocks: blocks.map(({ id, kind, text, lines }) => ({ id, kind, text, lines })),
        tail,
        note: parts.join(' · '),
        appends,
      };
    },
    /** What is on screen, as text (a gap's note included, as it shows). */
    text() {
      return blocks.map((b) => b.text).join('') + tail;
    },
  };
}

// git's unified diff as the Files viewer's rows: each line with its old and
// new line numbers, the hunk headers, and the header lines worth showing. No
// DOM: viewer-body-view.js draws the rows.

const HUNK = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/;
// The header lines worth showing: the rest (index, ---/+++) repeat the path.
const DIFF_META = /^(rename from|rename to|old mode|new mode|deleted file mode|new file mode) /;

/**
 * @typedef {object} DiffLine
 * @property {'hunk' | 'add' | 'del' | 'same'} kind 'hunk' also for a kept header line.
 * @property {number | null} old Its number in the old file.
 * @property {number | null} new Its number in the new one.
 * @property {string} text As git wrote it: a file's line keeps its sign.
 *
 * @typedef {{ diff: string, binary?: boolean, truncated?: boolean }} Diff
 *   An answer of the diff endpoints.
 */

/**
 * @param {string} text
 * @returns {DiffLine[]}
 */
export function diffLines(text) {
  /** @type {DiffLine[]} */
  const out = [];
  const head = (/** @type {string} */ line) => out.push({ kind: 'hunk', old: null, new: null, text: line });
  let oldN = 0;
  let newN = 0;
  let inHunk = false; // before the first @@ are git's headers (diff --git, index, ---, +++)
  for (const line of text.split('\n')) {
    const m = HUNK.exec(line);
    // A rename git didn't pair up diffs as two files: the second's headers
    // follow the first's last hunk.
    if (line.startsWith('diff --git ')) inHunk = false;
    else if (m) {
      [oldN, newN, inHunk] = [Number(m[1]), Number(m[2]), true];
      head(line);
    } else if (!inHunk && DIFF_META.test(line)) {
      // What a pure rename or a mode change consists of: it has no hunk.
      head(line);
    } else if (!inHunk || !line || line.startsWith('\\')) {
      // a header, the closing newline, "\ No newline at end of file"
    } else if (line[0] === '+') {
      out.push({ kind: 'add', old: null, new: newN++, text: line });
    } else if (line[0] === '-') {
      out.push({ kind: 'del', old: oldN++, new: null, text: line });
    } else {
      out.push({ kind: 'same', old: oldN++, new: newN++, text: line });
    }
  }
  return out;
}

/**
 * What a diff shows: a note in its place (an i18n key), or its rows — `cut`:
 * git stopped short.
 * @param {Diff} d
 * @returns {{ note: string } | { lines: DiffLine[], cut: boolean }}
 */
export function diffShown(d) {
  if (d.binary) return { note: 'files.diffBinary' };
  if (!d.diff.trim()) return { note: 'files.diffEmpty' };
  const lines = diffLines(d.diff);
  // Nothing git said is worth a row (a header shape not foreseen): say so,
  // rather than an empty box.
  if (!lines.length) return { note: 'files.diffEmpty' };
  return { lines, cut: !!d.truncated };
}

// files-list.js: what the Files panel's list shows — the change list, the
// folder tree, the tab stop and the arrows — decided from its state alone.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  TREE_PAGE,
  ancestorsOf,
  badgeText,
  changeMark,
  changeStat,
  changesList,
  isTouched,
  keyMove,
  revealPages,
  shownDirs,
  staleListings,
  tabStop,
  treeList,
  underDir,
} from '../../../lovia/web/static/js/files/files-list.js';

const file = (path, over = {}) => ({ path, is_dir: false, ...over });
const dir = (path, over = {}) => ({ path, is_dir: true, ...over });

const changes = (entries, over = {}) =>
  changesList(entries, {
    needle: '',
    othersOpen: false,
    truncated: false,
    byTask: new Set(),
    active: null,
    ...over,
  });
const kinds = (items) => items.map((i) => (i.kind === 'row' ? i.row.head : i.kind));

/** @param {Record<string, any[]>} listings */
const tree = (listings, over = {}) => ({
  listings: new Map(Object.entries(listings)),
  open: new Set(),
  shown: new Map(),
  loading: new Set(),
  cut: new Set(),
  ...over,
});
const list = (t, over = {}) => treeList(t, { needle: '', touched: [], active: null, ...over });
/** The tree as lines: "  name [open]" per row, and its notes. */
function lines(items, depth = 0) {
  const out = [];
  const pad = '  '.repeat(depth);
  for (const item of items) {
    if (item.kind === 'row') out.push(pad + item.row.name);
    else if (item.kind === 'dir') {
      out.push(`${pad}${item.row.name}${item.row.open ? '/' : '+'}`);
      if (item.group) {
        out.push(...lines(item.group.items, depth + 1));
        if (item.group.note) out.push(`${pad}  (${item.group.note})`);
      }
    } else if (item.kind === 'more') out.push(`${pad}(more ${item.left})`);
    else out.push(`${pad}(cut ${item.n})`);
  }
  return out;
}

// ---- Small decisions --------------------------------------------------------

test('ancestorsOf, underDir and shownDirs', () => {
  assert.deepEqual(ancestorsOf('a/b/c'), ['a', 'a/b']);
  assert.deepEqual(ancestorsOf('a'), []);
  // A linked folder's subfolders are named under the path it was opened by.
  const got = underDir('bl', [dir('blog/x'), file('blog/y.md'), dir('bl/z')]);
  assert.deepEqual(got.map((e) => e.path), ['bl/x', 'blog/y.md', 'bl/z']);
  assert.deepEqual(underDir('', [dir('a')]).map((e) => e.path), ['a']);
  // An open folder inside a closed one is not in view.
  assert.deepEqual(shownDirs(new Set(['a', 'a/b', 'c/d'])), ['a', 'a/b']);
});

test('a refresh drops the listings of folders it did not list and that are not open', () => {
  const open = new Set(['docs', 'src', 'src/app']);
  const stale = staleListings(['', 'docs', 'old', 'src', 'src/app', 'gone/x'], ['', 'docs'], open);
  // src opened while the refresh was out: its listing is newer, it stays.
  assert.deepEqual(stale, ['old', 'gone/x']);
});

test('a path is touched in either form', () => {
  assert.equal(isTouched('report.md', ['report.md']), true);
  assert.equal(isTouched('report.md', ['/home/me/ws/report.md']), true);
  assert.equal(isTouched('report.md', ['notes/report.md2']), false);
  assert.equal(isTouched('port.md', ['report.md']), false);
});

test('changeMark, changeStat and the badge', () => {
  assert.deepEqual(changeMark(file('a', { status: 'untracked' })), { fresh: true });
  assert.deepEqual(changeMark(file('a', { status: 'added', added: 3 })), { fresh: true });
  assert.deepEqual(changeMark(file('a', { status: 'modified', added: 2, removed: 1 })), {
    added: 2,
    removed: 1,
  });
  assert.equal(changeMark(file('a', { status: 'modified' })), null);
  const files = [
    file('a', { touched: true, added: 2, removed: 1 }),
    file('b', { touched: true, added: 5 }),
    file('c', { touched: false, added: 9 }), // not asked as this chat's
  ];
  assert.deepEqual(changeStat(files, (p) => p !== 'b'), { added: 2, removed: 1 });
  // The chat's file back as before the chat: said so, not left blank.
  assert.deepEqual(changeMark(file('a', { base: 'version', status: null })), { same: true });
  assert.equal(changeMark(file('a', { base: null, status: null })), null);
  // Some left uncounted (the server's byte budget): no sum at all.
  assert.deepEqual(changeStat(files, () => true, true), { added: 0, removed: 0 });
  assert.equal(badgeText(0), null);
  assert.equal(badgeText(9), '9');
  assert.equal(badgeText(10), '9+');
});

// ---- The change list ----------------------------------------------------------

const CHANGED = [
  file('notes/summary.md', { touched: true, status: 'untracked' }),
  file('report.md', { touched: true, status: 'modified', added: 2, removed: 1 }),
  file('README.md', { status: 'modified', added: 1 }),
  file('scratch.txt', { status: 'untracked' }),
];

test("this chat's files lead, the others fold", () => {
  const folded = changes(CHANGED);
  assert.deepEqual(kinds(folded.items), ['label', 'notes/summary.md', 'report.md', 'toggle']);
  assert.deepEqual(folded.items[3], { kind: 'toggle', count: 2, floor: false, open: false });
  assert.deepEqual(folded.rows.map((r) => r.head), ['notes/summary.md', 'report.md']);
  const row = folded.rows[0];
  assert.equal(row.name, 'summary.md');
  assert.equal(row.dir, 'notes');
  assert.equal(row.depth, -1);
  assert.equal(row.open, null);
  assert.deepEqual(row.mark, { fresh: true });
  assert.equal(row.icon, 'file-text');
  const open = changes(CHANGED, { othersOpen: true });
  assert.deepEqual(kinds(open.items), [
    'label',
    'notes/summary.md',
    'report.md',
    'toggle',
    'README.md',
    'scratch.txt',
  ]);
  // Git listed more than came back: the count is a floor, and a note says so.
  const cut = changes(CHANGED, { othersOpen: true, truncated: true });
  assert.equal(cut.items[3].floor, true);
  assert.deepEqual(cut.items.at(-1), { kind: 'cut', n: 2 });
});

test("this chat's files in the order it last wrote them, not the files' times", () => {
  // As the server sends them: newest file first (a.md was just put back).
  const entries = ['a.md', 'b.md', 'task.md', 'c.md'].map((p) => file(p, { touched: true }));
  const written = (p) => ['a.md', 'c.md', 'b.md'].indexOf(p); // b.md written last
  const { rows } = changes(entries, { written });
  // No call names task.md: after the rest, as the server had it.
  assert.deepEqual(rows.map((r) => r.path), ['b.md', 'c.md', 'a.md', 'task.md']);
  // What only kept versions name: by when they were kept, the latest first.
  const kept = ['old.sh', 'new.sh'].map((p) => file(p, { touched: true }));
  const keptAt = (p) => ({ 'old.sh': 1, 'new.sh': 2 })[p];
  assert.deepEqual(changes(kept, { keptAt }).rows.map((r) => r.path), ['new.sh', 'old.sh']);
});

test('without its own files the chat keeps its group; with nothing at all, the first-run note', () => {
  assert.deepEqual(kinds(changes(CHANGED.slice(2)).items), ['label', 'none', 'toggle']);
  assert.deepEqual(kinds(changes(CHANGED.slice(0, 2)).items), ['notes/summary.md', 'report.md']);
  assert.deepEqual(kinds(changes([]).items), ['first']);
});

test('the filter looks at the whole path, inside the fold too, and says when nothing matches', () => {
  const found = changes(CHANGED, { needle: 'scratch' });
  assert.deepEqual(kinds(found.items), ['toggle', 'scratch.txt']);
  assert.equal(found.items[0].open, false); // found, not unfolded
  assert.deepEqual(kinds(changes(CHANGED, { needle: 'notes/' }).items), ['notes/summary.md']);
  assert.deepEqual(kinds(changes(CHANGED, { needle: 'zzz' }).items), ['noMatch']);
  // The cut note is about the fold, not about what a filter found.
  assert.deepEqual(kinds(changes(CHANGED, { needle: 'md', truncated: true }).items), [
    'label',
    'notes/summary.md',
    'report.md',
    'toggle',
    'README.md',
  ]);
});

test('a change-list row marks the open file, a task\'s write and a deleted file', () => {
  const entries = [
    file('a.md', { touched: true }),
    file('b.md', { touched: true }),
    file('c.md', { status: 'deleted', removed: 4 }),
  ];
  const { rows } = changes(entries, { active: 'b.md', byTask: new Set(['b.md', 'c.md']), othersOpen: true });
  assert.deepEqual(rows.map((r) => [r.active, r.task]), [[false, false], [true, true], [false, false]]);
  assert.deepEqual(rows[2].mark, { added: 0, removed: 4 });
  // An untracked folder is a row of its own, named whole.
  const [folder] = changes([dir('drafts', { status: 'untracked' })], { othersOpen: true }).rows;
  assert.equal(folder.icon, 'folder');
  assert.equal(folder.dir, '');
});

// ---- The tree -------------------------------------------------------------------

const ROOT = [dir('docs'), dir('src'), file('README.md'), file('report.md')];

test('nothing while the root is on its way; a root that holds nothing says so', () => {
  assert.equal(list(tree({})), null);
  assert.equal(list(tree({ '': [] })).empty, 'emptyDir');
});

test('a folder opens in place, with its listing; open but unlisted, it is loading only when asked', () => {
  const t = tree({ '': ROOT, docs: [file('docs/api.md'), file('docs/guide.md')] });
  assert.deepEqual(lines(list(t).items), ['docs+', 'src+', 'README.md', 'report.md']);
  t.open.add('docs');
  t.open.add('src');
  assert.deepEqual(lines(list(t).items), ['docs/', '  api.md', '  guide.md', 'src/', 'README.md', 'report.md']);
  t.loading.add('src');
  assert.deepEqual(lines(list(t).items).slice(3, 5), ['src/', '  (loading)']);
  t.listings.set('src', []);
  t.loading.clear();
  assert.deepEqual(lines(list(t).items).slice(3, 5), ['src/', '  (empty)']);
});

test('tree rows: their place is their head, a level and a parent', () => {
  const t = tree(
    { '': ROOT, docs: [file('docs/api.md'), file('notes/link.md')] },
    { open: new Set(['docs']) },
  );
  const { rows } = list(t, { touched: ['report.md'], active: 'notes/link.md' });
  assert.deepEqual(
    rows.map((r) => [r.head, r.path, r.depth, r.parent, r.open]),
    [
      ['docs', 'docs', 0, null, true],
      ['docs/api.md', 'docs/api.md', 1, 0, null],
      // A file through a link: its place in the tree, its own path.
      ['docs/link.md', 'notes/link.md', 1, 0, null],
      ['src', 'src', 0, null, false],
      ['README.md', 'README.md', 0, null, null],
      ['report.md', 'report.md', 0, null, null],
    ],
  );
  assert.equal(rows[0].sticky, true);
  assert.equal(rows[0].icon, 'folder-open');
  assert.equal(rows[2].active, true);
  assert.deepEqual(rows.map((r) => r.touched), [false, false, false, false, false, true]);
  assert.equal(rows[4].dir, ''); // the tree shows no folder beside a name
  assert.equal(rows[5].mark, null);
});

test('a chain of lone folders is one row, named whole, open only when all of it is', () => {
  const t = tree({
    '': [dir('src')],
    src: [dir('src/app')],
    'src/app': [dir('src/app/core')],
    'src/app/core': [file('src/app/core/main.py')],
  });
  let { rows } = list(t);
  assert.deepEqual(rows.map((r) => [r.head, r.path, r.name, r.open]), [['src', 'src/app/core', 'src/app/core', false]]);
  assert.equal(rows[0].chain.length, 3);
  t.open = new Set(['src', 'src/app']);
  assert.equal(list(t).rows[0].open, false);
  t.open.add('src/app/core');
  ({ rows } = list(t));
  assert.deepEqual(rows.map((r) => [r.name, r.depth, r.parent]), [
    ['src/app/core', 0, null],
    ['main.py', 1, 0],
  ]);
  assert.equal(rows[1].icon, 'file-code');
  // A link to a folder ends a chain: it is a row of its own.
  const linked = tree({ '': [dir('a')], a: [dir('a/b', { symlink_target: '/x' })] });
  assert.equal(list(linked).rows[0].name, 'a');
});

test('a long folder shows a page, then more; a folder cut short says so', () => {
  const many = Array.from({ length: TREE_PAGE + 5 }, (_, i) => file(`many/f${i}.txt`));
  const t = tree({ '': [dir('many')], many }, { open: new Set(['many']) });
  let out = lines(list(t).items);
  assert.equal(out.length, 1 + TREE_PAGE + 1);
  assert.equal(out.at(-1), '  (more 5)');
  t.shown.set('many', TREE_PAGE * 2);
  out = lines(list(t).items);
  assert.equal(out.length, 1 + TREE_PAGE + 5);
  t.cut.add('');
  assert.equal(lines(list(t).items).at(-1), '(cut 1)');
});

test('the tree filter searches the listed rows of open folders and keeps the folders above a hit', () => {
  const t = tree(
    {
      '': ROOT,
      docs: [file('docs/api.md'), file('docs/guide.md')],
      src: [file('src/main.py')],
    },
    { open: new Set(['docs']) },
  );
  assert.deepEqual(lines(list(t, { needle: 'guide' }).items), ['docs/', '  guide.md']);
  assert.deepEqual(lines(list(t, { needle: 'main' }).items), []); // src is closed
  assert.equal(list(t, { needle: 'main' }).empty, 'noMatch');
  assert.deepEqual(lines(list(t, { needle: 'doc' }).items), ['docs/']); // the folder itself
  // A filter shows every listed row: no page, no "more".
  const many = Array.from({ length: TREE_PAGE + 5 }, (_, i) => file(`m/f${i}.txt`));
  const long = tree({ '': [dir('m')], m: many }, { open: new Set(['m']) });
  assert.equal(lines(list(long, { needle: 'f' }).items).length, 1 + TREE_PAGE + 5);
});

// ---- The tab stop and the keyboard ---------------------------------------------

test('the tab stop: the row asked for, else the focused, the open file\'s, the first', () => {
  const t = tree(
    { '': [dir('a', {}), file('b.md'), file('c.md')], a: [file('a/x.md')] },
    { open: new Set(['a']) },
  );
  const { rows } = list(t, { active: 'c.md' });
  assert.equal(tabStop(rows, {}), 'c.md');
  assert.equal(tabStop(rows, { focused: 'b.md' }), 'b.md');
  assert.equal(tabStop(rows, { focused: 'gone.md' }), 'c.md');
  assert.equal(tabStop(rows, { pinned: 'a/x.md', focused: 'b.md' }), 'a/x.md');
  assert.equal(tabStop(list(t).rows, {}), 'a');
  assert.equal(tabStop([], {}), null);
  // Asked for by what it names: the chain or link that shows it.
  const chain = tree({ '': [dir('src')], src: [dir('src/app')], 'src/app': [] });
  assert.equal(tabStop(list(chain).rows, { pinned: 'src/app' }), 'src');
});

test('the arrows: up, down, home, end; in the tree right opens or steps in, left closes or steps up', () => {
  const t = tree(
    { '': [dir('docs'), dir('src'), file('z.md')], docs: [file('docs/a.md'), file('docs/b.md')], src: [] },
    { open: new Set(['docs', 'src']) },
  );
  const { rows } = list(t);
  assert.deepEqual(rows.map((r) => r.head), ['docs', 'docs/a.md', 'docs/b.md', 'src', 'z.md']);
  assert.deepEqual(keyMove(rows, 0, 'ArrowDown'), { focus: 1 });
  assert.deepEqual(keyMove(rows, 4, 'ArrowDown'), null); // the last row stays
  assert.deepEqual(keyMove(rows, 0, 'ArrowUp'), null);
  assert.deepEqual(keyMove(rows, 3, 'Home'), { focus: 0 });
  assert.deepEqual(keyMove(rows, 0, 'End'), { focus: 4 });
  assert.deepEqual(keyMove(rows, 0, 'ArrowRight'), { focus: 1 }); // open: steps in
  assert.deepEqual(keyMove(rows, 3, 'ArrowRight'), null); // open and empty: nowhere
  assert.deepEqual(keyMove(rows, 0, 'ArrowLeft'), { toggle: 0 }); // open: folds
  assert.deepEqual(keyMove(rows, 2, 'ArrowLeft'), { focus: 0 }); // up to its folder
  assert.deepEqual(keyMove(rows, 4, 'ArrowLeft'), null);
  assert.deepEqual(keyMove(rows, 4, 'ArrowRight'), null); // a file
  assert.deepEqual(keyMove(rows, 0, 'Enter'), null); // the click does it
  t.open.delete('src');
  assert.deepEqual(keyMove(list(t).rows, 3, 'ArrowRight'), { toggle: 3 }); // closed: opens
  // The change list is flat: left and right do nothing.
  const flat = changes(CHANGED).rows;
  assert.deepEqual(keyMove(flat, 1, 'ArrowLeft'), null);
  assert.deepEqual(keyMove(flat, 0, 'ArrowRight'), null);
});

test('revealing a path pages each folder on the way far enough to show it', () => {
  const many = Array.from({ length: 450 }, (_, i) => dir(`many/d${i}`));
  const listings = new Map([
    ['', [dir('many')]],
    ['many', many],
    ['many/d420', [file('many/d420/x.md')]],
  ]);
  assert.deepEqual(revealPages(listings, new Map(), 'many/d420/x.md'), [['many', 3 * TREE_PAGE]]);
  assert.deepEqual(revealPages(listings, new Map([['many', 3 * TREE_PAGE]]), 'many/d420/x.md'), []);
  assert.deepEqual(revealPages(listings, new Map(), 'many/d3'), []);
});

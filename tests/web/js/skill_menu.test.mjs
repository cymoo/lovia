// skill-menu.js: when the composer's `/` menu opens, what it offers, and
// what picking a skill leaves in the message.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { evaluate, plain } from './composer_harness.mjs';

const { slashQuery, matchSkills, insertSkill } = evaluate(
  ['chat/composer/skill-menu.js'],
  ['slashQuery', 'matchSkills', 'insertSkill'],
);

test('opens only on a `/name` that starts the message', () => {
  assert.equal(slashQuery('/', 1), '');
  assert.equal(slashQuery('/rev', 4), 'rev');
  assert.equal(slashQuery('/rev', 2), 'r'); // the caret decides
  assert.equal(slashQuery('/rev and more', 4), 'rev');
  // Anywhere else, the model's rule ignores it — so does the menu.
  assert.equal(slashQuery(' /rev', 5), null);
  assert.equal(slashQuery('hi\n/rev', 7), null);
  assert.equal(slashQuery('hi /rev', 7), null);
  // Past the name: typing the message, not the name.
  assert.equal(slashQuery('/review ', 8), null);
  // A path is not a skill name.
  assert.equal(slashQuery('/src/foo.py', 11), null);
  assert.equal(slashQuery('/src/', 5), null);
  assert.equal(slashQuery('', 0), null);
});

const skills = [
  { name: 'review', description: 'r' },
  { name: 'pre-review', description: 'p' },
  { name: 'Init', description: 'i' },
  { name: 'deploy', description: 'd' },
];

test('filters by name: prefix matches first, then the rest, in catalog order', () => {
  const names = (q) => Array.from(matchSkills(skills, q), (s) => s.name);
  assert.deepEqual(names(''), ['review', 'pre-review', 'Init', 'deploy']);
  assert.deepEqual(names('rev'), ['review', 'pre-review']);
  assert.deepEqual(names('pre'), ['pre-review']);
  assert.deepEqual(names('init'), ['Init']); // case-insensitive
  assert.deepEqual(names('x'), []);
});

test('picking puts `/name ` at the start, replacing the name being typed', () => {
  assert.deepEqual({ ...insertSkill('/', 'review') }, { text: '/review ', caret: 8 });
  assert.deepEqual({ ...insertSkill('/re', 'review') }, { text: '/review ', caret: 8 });
  // The rest of the message stays; one separating space is reused, not doubled.
  assert.deepEqual({ ...insertSkill('/re the diff', 'review') }, { text: '/review the diff', caret: 8 });
  assert.deepEqual({ ...insertSkill('/rexx', 'review') }, { text: '/review ', caret: 8 });
  assert.deepEqual({ ...insertSkill('/\nline two', 'init') }, { text: '/init \nline two', caret: 6 });
});

// ---- the menu's list, and what a pick does --------------------------------
// The opening, Esc and late-answer rules are complete-menu.js's
// (composer_complete.test.mjs); the menu as drawn, #712's browser tests.

const COMMANDS = [
  { name: 'mcp', description: 'servers' },
  { name: 'rename', description: 'rename it', argument: 'New title' },
];
const SKILLS = [{ name: 'review', description: 'r' }];

/** skill-menu.js on stubs: `listSkills` answers with `skills` (or throws it). */
function slash(skills) {
  const asked = [];
  const context = evaluate(
    ['chat/composer/skill-menu.js'],
    ['slashItems', 'matchSlash', 'insertSlash', 'runsOnPick', 'loadSlash', 'slashKey'],
    {
      api: {
        listSkills: async (where) => {
          asked.push(where);
          if (skills instanceof Error) throw skills;
          return skills;
        },
      },
      store: { sessionId: 's1', agent: 'a' },
      listCommands: () => COMMANDS,
      draftWorkspaceRoot: () => null,
    },
  );
  return { ...context, asked };
}

test('commands come first, under their own heading, and hide a skill of their name', async () => {
  const { loadSlash, matchSlash, asked } = slash([
    ...SKILLS,
    { name: 'mcp', description: 'a skill named like a command' },
  ]);
  const { items } = await loadSlash();
  assert.deepEqual(plain(asked), [{ session_id: 's1' }]);
  const names = (list) => Array.from(list, (i) => i.name);
  assert.deepEqual(names(items), ['mcp', 'rename', 'review']);
  assert.deepEqual(Array.from(items, (i) => !!i.command), [true, true, false]);
  // Each group filters on its own: the command still leads.
  assert.deepEqual(names(matchSlash(items, 're')), ['rename', 'review']);
});

test('the commands are offered even when the skills cannot be listed', async () => {
  const { loadSlash } = slash(new Error('offline'));
  const { items } = await loadSlash();
  assert.deepEqual(Array.from(items, (i) => i.name), ['mcp', 'rename']);
});

test('a command taking nothing runs when picked, leaving the text after it; others wait', async () => {
  const { loadSlash, insertSlash, runsOnPick } = slash(SKILLS);
  const [mcp, rename, review] = (await loadSlash()).items;
  assert.ok(runsOnPick(mcp));
  assert.deepEqual(plain(insertSlash('/m', mcp)), { text: '', caret: 0 });
  // The whole token goes (past the caret too) and one space after it; the
  // rest stays for the next message, the caret at its start.
  assert.deepEqual(plain(insertSlash('/mc please look', mcp)), {
    text: 'please look',
    caret: 0,
  });
  assert.deepEqual(plain(insertSlash('/m\nfirst line', mcp)), { text: 'first line', caret: 0 });
  assert.deepEqual(plain(insertSlash('/m  two', mcp)), { text: ' two', caret: 0 });
  assert.ok(!runsOnPick(rename));
  // Left to finish and send.
  assert.deepEqual(plain(insertSlash('/ren', rename)), { text: '/rename ', caret: 8 });
  assert.ok(!runsOnPick(review));
  assert.deepEqual(plain(insertSlash('/re', review)), { text: '/review ', caret: 8 });
});

test('each row has its own key: a command and a skill of one name differ', async () => {
  const { loadSlash, slashKey } = slash([...SKILLS, { name: 'deploy', description: 'd' }]);
  const { items } = await loadSlash();
  assert.deepEqual(Array.from(items, slashKey), [
    'command:mcp',
    'command:rename',
    'skill:review',
    'skill:deploy',
  ]);
  assert.notEqual(slashKey({ name: 'x', command: true }), slashKey({ name: 'x' }));
});

// Built-in tool cards (builtin-views.js): the card line of lovia's own tools,
// and where they sit below the tool cards a deployer registers.
//
//   node --test tests/web/js/

import assert from 'node:assert/strict';
import { test } from 'node:test';

import './_english.mjs';
import {
  builtinSummary,
  movedNote,
  movedToBackground,
} from '../../../lovia/web/static/js/render/builtin-views.js';
import {
  registerToolCard,
  toolCardChain,
  toolCardField,
  toolLabel,
} from '../../../lovia/web/static/js/render/tool-cards.js';

test('a call reads as what it did and to what', () => {
  assert.equal(builtinSummary('read_file', { path: 'src/a.py' }), 'Read file src/a.py');
  assert.equal(builtinSummary('restore_file', { path: 'a.md' }), 'Restore file a.md');
  assert.equal(builtinSummary('describe_image', { path: 'shot.png' }), 'Describe image shot.png');
  // A listing restores nothing: the default line.
  assert.equal(builtinSummary('restore_file', { path: 'a.md', list_versions: true }), null);
  assert.equal(builtinSummary('shell', { command: 'ls -la\n  | wc -l' }), '$ ls -la | wc -l');
  // A described command reads as its description; tools.js keeps the command beneath.
  assert.equal(
    builtinSummary('shell', { command: 'ls -la', description: ' List files ' }),
    'List files',
  );
  assert.equal(builtinSummary('shell', { command: 'ls', description: '  ' }), '$ ls');
  assert.equal(builtinSummary('web_search', { query: 'lovia' }), 'Web search “lovia”');
  assert.equal(builtinSummary('web_fetch', { url: 'https://x.dev' }), 'Web fetch https://x.dev');
  // Retired names keep their lines, so older chats read the same.
  assert.equal(builtinSummary('read_page', { url: 'https://x.dev' }), 'Web fetch https://x.dev');
  assert.equal(builtinSummary('http_request', { url: 'https://x.dev' }), 'HTTP request GET https://x.dev');
  assert.equal(builtinSummary('list_files', {}), 'List files');
  assert.equal(builtinSummary('list_files', { path: '.' }), 'List files');
  assert.equal(builtinSummary('list_files', { path: 'src' }), 'List files src');
  assert.equal(builtinSummary('now', undefined), 'Check the time');
  assert.equal(builtinSummary('ask_human', { question: 'Which?' }), 'Question for you');
  assert.equal(
    builtinSummary('show_chart', { option: { title: [{ text: 'Sales' }] } }),
    'Chart Sales',
  );
  assert.equal(builtinSummary('show_table', { columns: ['a'], rows: [] }), 'Table');
  assert.equal(builtinSummary('start_session', { instruction: 'x', title: 'Tides' }), 'Start a chat “Tides”');
  // A deferred MCP tool reads as the tool it runs; its search, as a search.
  assert.equal(
    builtinSummary('call_mcp_tool', { tool: 'gh__create_issue', arguments: { title: 'x' } }),
    'gh__create_issue',
  );
  assert.equal(builtinSummary('call_mcp_tool', '{"tool": "gh__get_pr"}'), 'gh__get_pr');
  assert.equal(builtinSummary('call_mcp_tool', {}), null);
  assert.equal(builtinSummary('search_mcp_tools', { query: 'issue' }), 'Find MCP tools “issue”');
  assert.equal(builtinSummary('start_session', { instruction: 'x' }), 'Start a chat');
  // A background task is named by its prompt's first line, as its row is.
  assert.equal(
    builtinSummary('spawn_subagent', { prompt: 'Audit the endpoints\n\nLook at orders.py.' }),
    'Start task “Audit the endpoints”',
  );
  assert.equal(builtinSummary('wait_subagents', {}), 'Wait for tasks');
  assert.equal(builtinSummary('cancel_subagent', { id: 't1' }), 'Stop task t1');
});

test('arguments that do not fit keep the default line', () => {
  assert.equal(builtinSummary('read_file', { file: 'a.py' }), null); // look-alike tool
  assert.equal(builtinSummary('read_file', undefined), null); // unparsable / too large
  assert.equal(builtinSummary('shell', { command: '  ' }), null);
  assert.equal(builtinSummary('shell', { description: 'List files' }), null); // no command
  assert.equal(builtinSummary('my_tool', { path: 'a' }), null);
});

test('labels name a built-in tool; others keep their name', () => {
  assert.equal(toolLabel('read_file'), 'Read file');
  assert.equal(toolLabel('web_fetch'), 'Web fetch');
  assert.equal(toolLabel('http_request'), 'HTTP request');
  assert.equal(toolLabel('order_status'), 'order_status');
});

test("a deployer's tool card — even the '*' fallback — beats the built-in one", () => {
  const builtin = toolCardField('edit_file', 'summary');
  assert.ok(builtin);
  const any = () => null; // covers only some tools
  registerToolCard('*', { summary: any });
  const own = () => 'own';
  registerToolCard('edit_file', { summary: own });
  // Most specific first; a summary that returns nothing hands over to the
  // next, so a partial '*' leaves lovia's own lines in place.
  assert.deepEqual(toolCardChain('edit_file', 'summary'), [own, any, builtin]);
  assert.deepEqual(toolCardChain('write_file', 'summary').slice(0, 1), [any]);
  assert.equal(toolCardChain('write_file', 'summary').length, 2);
  assert.deepEqual(toolCardChain('order_status', 'summary'), [any]);
});

// What workspace/tools.py _render_moved writes (tests/web pins the regex).
const HEAD = "moved to background as process bg-1a2b3c (pid 42) after 300s: still running. read_process_output('bg-1a2b3c') reads what it writes from here on; kill_process('bg-1a2b3c') stops it.";

test('a command moved to the background at its timeout: its process, wait and output', () => {
  assert.deepEqual(movedToBackground(`${HEAD}\n--- output so far ---\nbuilding\n50%`), {
    id: 'bg-1a2b3c',
    seconds: 300,
    text: 'building\n50%',
  });
  // Older output dropped: the note stays with the output.
  const dropped = '[... earlier output dropped: only the newest output is kept ...]';
  assert.equal(movedToBackground(`${HEAD}\n--- output so far ---\n${dropped}\nz`)?.text, `${dropped}\nz`);
  assert.deepEqual(movedToBackground(`${HEAD}\n(no output so far)`), { id: 'bg-1a2b3c', seconds: 300, text: '' });
  const quick = movedToBackground('moved to background as process bg-1 (pid 7) after 2.5s: it has since exited with code 0.');
  assert.deepEqual(quick, { id: 'bg-1', seconds: 2.5, text: '' });
  // A backend that names no wait, and results that are something else.
  assert.equal(movedToBackground('moved to background as process bg-1 (pid 7): still running.')?.seconds, null);
  assert.equal(movedToBackground('started background process bg-1 (pid 7). read_process_output'), null);
  assert.equal(movedToBackground('exit code: 0\nmoved to background as process bg-1 (pid 7)'), null);
});

test('the card says how long the command ran before it moved', () => {
  assert.equal(movedNote(300), 'Moved to the background after 5 min');
  assert.equal(movedNote(90), 'Moved to the background after 1.5 min');
  assert.equal(movedNote(3), 'Moved to the background after 3 s');
  assert.equal(movedNote(null), 'Moved to the background');
});

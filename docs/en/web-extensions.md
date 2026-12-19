# Extending the page

Scripts of your own build on the chat page through `window.lovia`: tool cards,
message actions, slash commands, views, and renderers for tool results. For
the files, tokens and template blocks around them, see
[Customizing the page](web-customizing.md).

## Extension scripts

`ChatUI(scripts=[...])` lists ES modules the page imports **before it starts**,
so whatever they register — a [component renderer](#ui-components), a
[tool card](#tool-cards) — is in place for the first render. They reach the
page through `window.lovia`, its one public script API; the other modules are
internal and may move between releases.

| `window.lovia` | Description |
| --- | --- |
| `version` | The lovia version serving the page, for feature checks |
| `ready` | A promise that settles once the app's start is over: the page is wired up, the first chat-list request and the chat in the URL have loaded or failed, and the [view](#views) in the URL is open. It stays pending if the page finds the user signed out |
| `state` | A frozen snapshot: `sessionId` (null for a new chat), `agent`, `theme`, `lang`, `busy` (a run is streaming in), `view` (the open [view](#views), or null), `workspaceRoot` (the chat's [directory](web-server.md#per-chat-directories-and-permission-modes) — a new chat's pick — or null where chats have none), `mode` (the [permission mode](web-server.md#per-chat-directories-and-permission-modes) it runs in: `"readonly"`, `"coding"`, `"trusted"`, or null when not known), `model` (the model id it runs on, or null). Read it again for the current one; it is the same object until a field changes, and the `state` [event](#events) says when |
| `on(event, fn)` | Listen for an [event](#events); returns a function that stops listening |
| `send(text)` | Send `text` as the user; while a run streams it is queued for the next turn |
| `setDraft(text)` | Put `text` in the composer for the user to edit and send |
| `newChat()` / `openChat(id, { entry, latest })` | Show a new chat / chat `id`, closing any view; with `entry`, [at that message](#opening-a-chat-at-a-message); with `latest: true`, at its end |
| `toast(text, { type, timeout, action })` | A transient notice; `type` is `"info"` (default) or `"error"`; `timeout` is 1–2147483647 ms, or `0` to keep it until clicked; `action: { label, run }` adds a button that runs `run` and dismisses the notice |
| `fetch(path, init)` | `fetch` for an app route — yours, or one of the [HTTP API](http-api.md)'s: `path` starts with `/` and gets the [path prefix](web-security.md#serving-under-a-path-prefix); a 401 gets the page's sign-in handling |
| `url(path)` | The URL of an app path, path prefix included — for `<img src>`, `EventSource`, links |
| `t(key, params)` | A UI string in the page's language, including your [own keys](web-customizing.md#wording-and-languages) |
| `addMessages(lang, strings)` | Add or override UI strings for `lang` from a script, as [`ChatUI(messages=)`](web-customizing.md#wording-and-languages) does — but it adds no language: strings for one the page doesn't have are kept, never shown. Marked elements (`data-i18n`, …) of those keys take them at once; other text already drawn keeps its words, so call it at your script's top level |
| `registerRenderer(kind, renderer)` / `getRenderer(kind)` | [UI components](#ui-components) |
| `registerToolCard(name, card)` | [Tool cards](#tool-cards) |
| `registerMessageAction(id, action)` / `refreshMessageActions()` | [Message actions](#message-actions) |
| `registerCommand(name, command)` | [Commands](#commands) |
| `registerView(id, view)` / `openView(target)` / `closeView()` | [Views](#views) |
| `registerPalette(id, { label })` | [Palettes](#palettes) |
| `provideContext(key, fn)` | Add `key` to the context runs start with, read from `fn()` at send time — see [Run deps](web-server.md#run-deps) |
| `preact` | The page's own Preact and htm, for function components — see [With the page's Preact](#with-the-pages-preact) |

Every `register*` call, `provideContext` and `addMessages` return a function
that undoes it, like `on`. Undoing brings back what it replaced under the same key (a
built-in renderer you wrapped, an earlier view), whatever order the undos
come in.

Every `register*` call checks its object the same way: a field it doesn't
know throws a `TypeError` naming it (a typo like `snapshop` fails at once
instead of being ignored), and what it keeps is a frozen shallow copy —
changing your object afterwards changes nothing, and `getRenderer` returns
that frozen copy. Pass a plain object (a class instance is refused), and keep
state in a closure, not on the object.

```js
// ui/acme.js
const { lovia } = window;

lovia.ready.then(() => {
  console.info(`Acme extensions on lovia ${lovia.version}`);
});

// A button the template put in the composer_actions block.
document.getElementById('acme-summarize')?.addEventListener('click', () => {
  lovia.send(lovia.t('acme.summarizePrompt'));
});
```

Don't `await lovia.ready` at the top level of a script: the page waits for your
script before it starts, so the two would wait on each other until the
5-second limit below. A script that fails to load shows an error toast with
the reason, and the page starts without it. One still loading after 5 seconds stops holding up the
start; it keeps loading and registers when it lands. Scripts are your own code,
with the page's full privileges, so self-host third-party code in `assets`
rather than loading it from someone else's CDN.

For editor completion and type checks, reference the declarations shipped with
lovia. `lovia web init-ui` copies them into your directory as `lovia.d.ts`,
so the reference is relative and works on every machine you commit it to; after
upgrading lovia, `lovia web init-ui ui --types` refreshes the copy. It is
served with the rest of `assets`, which is harmless: the same file is public
in lovia's own static files.

```js
// @ts-check
/// <reference path="./lovia.d.ts" />
```

The file declares every public type as a global prefixed `Lovia` —
`LoviaApi`, `LoviaRenderer`, `LoviaToolCard`, `LoviaView`, `LoviaCommand`, … —
and stands on its own, so a TypeScript project (strict, no `allowJs`) can
include it too.

### Opening a chat at a message

`openChat(id, { entry })` opens a chat at one of its messages: earlier history
loads until the message is drawn, it scrolls into view and flashes once. The
sidebar search does the same with the hit it found. An entry names a message
by where it is in the chat's record: `{ run, index }`, its run's id and its
place in that run's entries. A rewind cuts runs rather than renumbering them,
so a stored entry never lands on another message; one the chat no longer has
(rewound, or in a run that hasn't finished) just opens the chat. A malformed
one throws a `TypeError`.

```js
await lovia.openChat(todo.chat, { entry: todo.entry }); // e.g. { run: '9f2c…', index: 3 }
```

Where one comes from: a search hit (`GET /api/sessions?q=`) carries its
`entry`, so does a [message action](#message-actions)'s `msg`, and a tool can
name the message it was called about from its `RunContext` — `ctx.run_id`,
and the entry's place in `ctx.run_entries`, this run's own entries:

```python
@tool
async def note(ctx: RunContext[Any], text: str) -> str:
    """Note what the user just asked for."""
    entries = ctx.run_entries
    said = max(
        i for i, e in enumerate(entries)
        if isinstance(e, InputEntry) and e.role == "user"
    )
    save(text, chat=ctx.session_id, entry={"run": ctx.run_id, "index": said})
    return "Noted."
```

To bring the user to what just happened, or to a card that waits for them,
pass `{ latest: true }` instead: the chat's end, following new output.
Another chat opens there anyway; the one already on screen otherwise stays
where the reader left it. With `entry` it is ignored.

## Events

Events describe what the page on screen does, and `lifecycle` what the server
reports. A listener that throws is logged and doesn't stop the others.

| Event | Payload | When |
| --- | --- | --- |
| `chat` | `{ sessionId }` | Another chat is on screen (`null`: a new one); also when a new chat gets saved |
| `run-start` | `{ sessionId }` | A run began streaming into the chat: sent, or reattached after a reload |
| `run-end` | `{ sessionId, status, usage }` | The chat stopped streaming it. `status`: `done` (answered), `error`, `cancelled` (stopped by the user), `detached` (the user switched chats or the connection dropped; the run may go on server-side), or `waiting` (the run suspended on an approval card; answering the card resumes it). `usage` is the answered run's token usage, else `null` |
| `theme` | `{ theme }` | The page's colors changed: light or dark (`theme`) took effect, or a person picked a palette, accent or background in Settings → Appearance. Redraw what you drew from the tokens |
| `state` | the new `lovia.state` | A field of `lovia.state` changed — the agent or the open [view](#views) among them, which have no event of their own. Changes made together give one event, sent once the page's task is over — after the events above that the change raised |
| `lifecycle` | `{ event, data }` | An event of the server's [lifecycle stream](http-api.md#lifecycle-events), after the page's own handling: `event` is its name (`run_finished`, `session_created`, …; ignore one you don't know), `data` its payload. `event: 'open'` (`data: null`): the stream (re)connected, and what happened while it was down was not sent — refetch what you show. None come while the stream is down, nor where the page polls instead (no `EventSource`, or the browser gave up on the stream) |

```js
lovia.on('run-end', ({ status, usage }) => {
  if (status === 'done') analytics.track('reply', { tokens: usage?.total_tokens });
});
lovia.on('lifecycle', ({ event }) => {
  if (event === 'open' || event === 'run_finished') refreshDashboard();
});
```

## Tool cards

Every tool call shows as a card: its name and arguments on one line, the
parameters and result inside. `registerToolCard` changes how a tool's cards
read — useful for the tools you don't control (MCP servers, say), and for
end-user deployments where `order_status(id: …)` means nothing to the reader.
lovia's own tools already read this way — "Read file a.md", "$ ls -la",
"Web search “…”" — and a card you register, the `'*'` fallback included, takes
precedence over theirs:

```js
// One line in place of name(args), for every tool without a card of its own;
// null hands over to the next card (lovia's line for its own tools), and in
// the end keeps name(args).
const labels = { order_status: 'Looking up an order' };
lovia.registerToolCard('*', { summary: (tool) => labels[tool.name] ?? null });

lovia.registerToolCard('web_search', {
  summary: (tool) =>
    tool.status === 'done' ? `Searched “${tool.args?.query}”` : `Searching “${tool.args?.query}”…`,
  // Draw the card's body; called again on every change of `tool`.
  render(el, tool) {
    if (tool.status !== 'done') return;
    const list = document.createElement('ol');
    for (const hit of JSON.parse(tool.result).results ?? []) {
      const link = document.createElement('a');
      link.href = hit.url;
      link.target = '_blank';
      link.textContent = hit.title; // never innerHTML: tool output is untrusted
      const item = document.createElement('li');
      item.append(link);
      list.append(item);
    }
    el.replaceChildren(list);
  },
});
```

| `card` field | Description |
| --- | --- |
| `summary(tool)` | The card's one-line summary instead of `name(args)`; `null` or `undefined` falls through to the `'*'` card, then lovia's own line, then `name(args)`. Hovering shows the call it stands for |
| `render(el, tool, ctx)` | Draw the card's body into `el`. Same contract as a [component renderer](#ui-components) (`ctx`, an optional cleanup function), and the raw result stays one "Source" toggle away |
| `snapshot(tool, ctx)` | Static HTML for the chat's HTML export |

- `tool` is a frozen snapshot of the call: `id`, `key` (the card's own number,
  unique in the page — some providers reuse `id`s), `name`, `args` (parsed; absent
  when over 256 KB or unparsable), `status` (`running`, `awaiting` the user,
  `done`, `error`), `result` (the output text, once settled), `isError`,
  `images`, and `progress` (the latest [reported progress](tools.md#reporting-progress)
  of a running call — `{ message, progress, total }` — else `null`). A card's
  functions run again whenever it changes.
- The card for a tool's name wins over the `'*'` card, field by field: a card
  with only `summary` still gets the `'*'` card's `render`.
- A result that is itself a [UI component](#ui-components) keeps drawing as
  that component; the card's `summary` still applies.
- Hiding a tool's cards is CSS's job (`[data-part="tool"][data-tool="…"]`, see
  [Styling](web-customizing.md#styling)), not a registered card's.
- Kinds starting with `lovia.` are lovia's own: `registerRenderer` and
  `ui_result` reject them.

## Message actions

`registerMessageAction(id, action)` adds a button to the messages' footers,
beside copy: rate an answer, report it, save it to notes. lovia keeps none of
that data — the action calls a route of your own:

```js
const ratings = new Map(); // ref → 'up' | 'down', for the chat on screen

lovia.registerMessageAction('rate-up', {
  label: 'Good answer',
  icon: '👍',
  when: (msg) => msg.role === 'assistant' && msg.ref !== null,
  pressed: (msg) => ratings.get(msg.ref) === 'up',
  async run(msg) {
    const res = await lovia.fetch('/feedback', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ session_id: msg.sessionId, ref: msg.ref, rating: 'up' }),
    });
    if (!res.ok) throw new Error('Could not save the rating'); // shown as a toast
    ratings.set(msg.ref, 'up');
    lovia.refreshMessageActions(); // draw it pressed
  },
});
```

| `action` field | Description |
| --- | --- |
| `label` | The tooltip and accessible name |
| `icon` | SVG markup of your own, text such as an emoji, or the name of a built-in icon (`copy`, `list`, `braces`, …); the label when absent. A lower-case word that names no built-in icon is taken for a mistyped name: it throws, and the error lists the names |
| `when(msg)` | Whether `msg` shows the action; every message when absent |
| `pressed(msg)` | Draw the button pressed (`aria-pressed`), e.g. a rating already given. A pressed button stays in view, at the edge of its row (the left of a reply's, the right of your message's) |
| `run(msg)` | Called on a click; may be async, and the button is disabled until it settles. An error it throws shows as a toast |

- `msg` is a frozen snapshot: `sessionId`, `role` (`user` or `assistant`),
  `text` (Markdown, what copy takes), `ref` and `entry`.
- `ref` names a user message — `"<run_id>:<n>"`, the `run_id` of its run's
  [leg](http-api.md#run-records), as a hook's `ctx.run_id` — and a reply carries the
  `ref` of the message it answers, so `(sessionId, ref)` is the key for data
  you keep about a message. It survives reloads, and it never names another
  message: rewinding cuts a message's ref out for good, so an edited question
  or a regenerated answer gets a new one, and an old rating never lands on new
  text.
- `ref` is `null` until the server names the message: when its run finishes,
  or on the next load of the chat for a run that failed or was stopped (and
  for every run when the chat store keeps no checkpoints).
  `when: (msg) => msg.ref !== null` holds an action back until then; one that
  needs no ref (quote, translate) shows at once.
- `entry` is where the message is, for
  [`openChat(msg.sessionId, { entry: msg.entry })`](#opening-a-chat-at-a-message):
  a user message's own entry, a reply's first answer. It comes with `ref`,
  and is `null` while `ref` is (and on a reply with no answer in it). A
  bookmark keeps both: `ref` to key it, `entry` to go back to it.
- Actions show on settled messages: none on a reply still streaming in or a
  message still queued.
- `when` and `pressed` are asked when a footer is drawn. After the state they
  read changes (a rating saved, ratings fetched for the chat that came on
  screen), call `lovia.refreshMessageActions()`. Registering under an `id`
  again replaces the action; the function `registerMessageAction` returns
  removes it, bringing back the one it replaced.

`examples/35_web_feedback.py` is a complete version: 👍 / 👎 on answers kept
in SQLite by its own routes, a report page, and a Quote action.

## Commands

`registerCommand(name, command)` adds a slash command to the composer. A
message that starts with `/name` runs it in the page and is not sent to the
model; the `/` menu lists commands ahead of the chat's skills.

```js
lovia.registerCommand('ticket', {
  description: 'Open a support ticket for this chat',
  argument: 'Subject',
  when: () => lovia.state.sessionId !== null,
  async run({ args, sessionId }) {
    const res = await lovia.fetch('/tickets', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ session_id: sessionId, subject: args }),
    });
    if (!res.ok) throw new Error('Could not open the ticket'); // shown as a toast
    lovia.toast('Ticket opened');
  },
});
```

| `command` field | Description |
| --- | --- |
| `description` | One line, shown beside the name in the menu |
| `argument` | What goes after the name — a placeholder such as `Subject`. With one, picking the command from the menu leaves `/name ` to finish and send; without, it runs on the pick, leaving any text after the name in the composer — and a message with more after the name is sent as a message, not run |
| `when()` | Whether the command is offered now; always when absent |
| `run({ args, sessionId })` | `args` is the text after the name, trimmed; `sessionId` is `null` in a new chat. May be async; an error it throws shows as a toast |

- `name` is lower-case letters, digits and `-`, starting with a letter. Registering a name again
  replaces the command — a built-in included (`/branch`, `/goal`; each shows
  only where it applies) — and the function `registerCommand` returns brings
  the earlier one back.
- A command that should *say* something to the model calls `lovia.send(text)`
  — that is all `/goal` does, with a prompt of its own. One that should
  prefill the composer calls `lovia.setDraft(text)`.
- A command wins over a skill of the same name: the message never reaches
  the model. A `/name` that is no command is sent as typed, where it may
  [name a skill](skills.md#calling-a-skill-by-name).

## Views

A view is a page of your own in the main area, in place of the chat: a
dashboard, a settings form, a list of records. Register it; `nav` puts a link
to it in the sidebar:

```js
const chartIcon =
  '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.75"><path d="M5 20V10M12 20V4M19 20v-7"/></svg>';

lovia.registerView('dashboard', {
  title: 'Dashboard',
  nav: { icon: chartIcon },
  async render(el, ctx) {
    const res = await lovia.fetch('/acme/stats');
    el.replaceChildren(drawStats(await res.json(), { tab: ctx.path }));
    const off = lovia.on('theme', redrawCharts);
    return off; // called when the view closes or draws again
  },
});
```

| `view` field | Description |
| --- | --- |
| `title` | The top bar's title while the view is open |
| `nav` | `{ icon, label, pinned }`, all optional: a link to the view in the sidebar, drawn like the bundled items — after them and the template's `sidebar_nav` links, in the order the views were registered. `label` defaults to `title`. `icon` is SVG markup of your own, text such as an emoji, or the name of a built-in icon (`nav: { icon: 'list' }`), as for a [message action](#message-actions); an item with no icon is left out of the collapsed sidebar. The sidebar holds three such links: with more, two show and the rest wait under **More**, where a pin puts one back (right-click a link → **Unpin** moves it there). `pinned: false` starts the view under More however few there are — for a page opened once in a while. The user's pick is kept in the browser and decides from then on; the collapsed sidebar shows every icon. Undoing the registration removes the link |
| `render(el, ctx)` | Draw the view into `el`, on each opening and each change of its path. May be async; return a cleanup function. `ctx.path` is what follows the id in `?view=<id>/<path>` (`''` when nothing does) |

Without `nav`, link to the view yourself — any plain link opens it, such as
one in the `sidebar_nav` block:

```html+jinja
{% block sidebar_nav %}
<a href="?view=dashboard">Dashboard</a>
{% endblock %}
```

- **A view covers the chat, it doesn't leave it.** The chat stays current
  underneath (`state.sessionId`), a run keeps streaming, and the view's
  state lives in the URL beside the chat's: `?session=…&view=dashboard`.
- **Links.** A plain click on a link to `?view=<id>[/<path>]` opens the view
  in place; a middle or ⌘/Ctrl click opens it in a new tab, which starts on
  that view. `?view=` (empty) returns to the chat. Write them relative, as
  above, so they hold under a [path prefix](web-security.md#serving-under-a-path-prefix).
  Links inside messages are left alone: model output doesn't navigate.
- **Back to the chat.** Clicking any chat — the current one too — starting
  a new chat, `lovia.openChat`, `lovia.newChat` and `lovia.closeView()`
  close the view. `lovia.send` doesn't: the message goes to the chat
  underneath. While a view is open and the chat starts waiting on the user
  (an approval, a question), the page says so. On a phone, opening a view
  or a chat closes the sidebar drawer.
- **What shows.** The top bar stays, with the view's title and your
  `topbar_actions`; the parts that belong to the chat hide. The view draws in
  `[data-part="view"]`, which you may style. It pads your content: 20px at
  the sides, as the top bar does, so text starts under the bar's title, and
  40px at the bottom, so the end of a scrolled view doesn't sit on the
  window's edge. A view that runs edge to edge — a map, a wide table — takes that away with
  `[data-part="view"] { padding: var(--lv-topbar-h) 0 0; }`. A link in `sidebar_nav` to the
  open view gets `aria-current="page"` (compared by id, so `?view=exec`
  stays current on `exec/perf`).
- **Lifecycle.** The previous cleanup runs before each draw. A render that
  throws shows a notice in the view, with the error's message; an async one that lands after the view
  was left is cleaned up at once. Registering under an `id` again redraws it
  if open; the function `registerView` returns removes it, and an open view
  then shows the view it replaced, or closes. A theme switch doesn't redraw a view (it would
  lose form input and scroll), so listen for `theme` if yours follows it.
- `openView(target)` throws for an id with no view; a link to one, or one in
  the URL at start, shows a notice instead. Ids use `a-z`, `0-9` and `-`;
  ids starting `lovia` are reserved.

### With the page's Preact

`lovia.preact` is the Preact (11) the page itself runs, with
[htm](https://github.com/developit/htm) for JSX-like templates in plain JS:
nothing to ship, no import map, no build step. It holds what function
components need — `html`, `h`, `render`, `Fragment`, `createContext`,
`createRef`, `createPortal`, and the hooks `useState`, `useReducer`,
`useEffect`, `useLayoutEffect`, `useRef`, `useMemo`, `useCallback`,
`useContext`, `useId` — each doing what Preact's does. It works the same in a
`ChatUI(scripts=)` script and in an [installable extension](web-writing-extensions.md).

```js
const { html, render, useState } = lovia.preact;

function Counter() {
  const [n, setN] = useState(0);
  return html`<button class="acme-count" onClick=${() => setN(n + 1)}>${n}</button>`;
}

lovia.registerView('counter', {
  title: 'Counter',
  render(el) {
    render(html`<${Counter} />`, el);
    return () => render(null, el); // unmount: the components' effects clean up
  },
});
```

Keep the tree inside the element lovia hands you, and unmount it in the
cleanup. Style it with classes of your own and the
[design tokens](web-customizing.md#styling) — `.acme-count { border: 1px solid
var(--lv-border); }` — and the page's [form controls](#form-controls), not
with its other `lv-` classes, which are internal.
This member is outside the [1.0 contract](stability.md#not-covered): it
follows the page's Preact, so a new Preact major would change it.

### With a component framework

`render(el, ctx)` hands you an element and takes back a cleanup, so any
library that mounts into an element can draw the view — still with no build
step. Put the library's ES module files in your `assets` directory, map their
bare names in the `head` block, and import them in your script. With Preact
and [htm](https://github.com/developit/htm) (JSX-like templates in plain JS):

```html+jinja
{% block head %}
<script type="importmap">
{ "imports": {
  "preact": "{{ url_for('ui-assets', path='vendor/preact.js').path }}",
  "preact/hooks": "{{ url_for('ui-assets', path='vendor/preact-hooks.js').path }}",
  "htm": "{{ url_for('ui-assets', path='vendor/htm.js').path }}",
  "htm/preact": "{{ url_for('ui-assets', path='vendor/htm-preact.js').path }}"
} }
</script>
{% endblock %}
```

```js
import { html, render as mount } from 'htm/preact';
import { useState } from 'preact/hooks';

function Stats({ stats }) {
  const [tab, setTab] = useState('day');
  return html`…`;
}

lovia.registerView('dashboard', {
  title: 'Dashboard',
  async render(el) {
    const res = await lovia.fetch('/acme/stats');
    mount(html`<${Stats} stats=${await res.json()} />`, el);
    return () => mount(null, el); // unmount: the components' effects clean up
  },
});
```

- `url_for('ui-assets', …)` keeps the URLs right under a
  [path prefix](web-security.md#serving-under-a-path-prefix).
- Load the data in `render` and pass it down: a failed load then shows the
  view's notice, as it would without a framework.
- The library owns `el` and nothing else: draw the rest of the page through
  `window.lovia`, not into its elements.
- Lit and Vue's `vue.esm-browser.prod.js` work the same way. A framework that
  needs a compiler (Svelte, JSX) works too, if you build it yourself and list
  the output in `scripts`.
- Tailwind (or shadcn/ui on it) can style a view: lovia's `lv-` names never
  meet its utilities or theme variables. Leave out Preflight, its global reset,
  which would restyle the whole page; scope a reset to the view's element
  instead.

[`examples/33_web_extensions.py`](../../examples/33_web_extensions.py) draws
its docs view this way.

### With a bundler

An entry in `ChatUI(scripts=[...])` may be a URL, so in development it can
point at a Vite dev server and in production at the built file:

```python
def ui(dev_server: str | None) -> ChatUI:
    if dev_server:  # Vite serves the source with HMR and injects the CSS
        return ChatUI(assets="ui", scripts=[f"{dev_server}/src/dev.ts"])
    return ChatUI(assets="ui", scripts=["dist/app.js"], styles=["dist/app.css"])
```

The lovia page is the host, not Vite's `index.html`, which changes three
things in the Vite config and adds one file:

```ts
// vite.config.ts
export default defineConfig(({ command }) => ({
  plugins: [react()],
  // Library mode leaves process.env.NODE_ENV for a consumer to replace;
  // here the browser is the consumer.
  define:
    command === 'build' ? { 'process.env.NODE_ENV': JSON.stringify('production') } : {},
  // No index.html to crawl: name the entry, or the first request fails
  // (504 Outdated Optimize Dep) while Vite re-bundles the dependencies.
  optimizeDeps: { entries: ['src/dev.ts'] },
  // Asset URLs must point back at Vite, not at the lovia page's origin.
  server: { port: 5173, strictPort: true, origin: 'http://localhost:5173' },
  build: {
    outDir: '../ui/dist',
    lib: { entry: 'src/main.tsx', formats: ['es'], fileName: () => 'app.js', cssFileName: 'app' },
  },
}));
```

```ts
// src/dev.ts: the dev entry. Vite's index.html would install React
// Refresh's preamble; here it must come before any component module.
import '@vitejs/plugin-react/preamble';
import './main';
```

- `vite build` emits one ES module (plus its CSS), which the page imports
  like any other script; `src/main.tsx` registers the views.
- The page imports the dev entry from another origin (`localhost:5173`).
  Vite's default `server.cors` allows pages on `localhost` and `127.0.0.1`;
  serve the lovia page from another host and you must list it there.
- A script still loading after 5 seconds stops holding up the page's start
  (see [Extension scripts](#extension-scripts)), so a slow first dev load
  registers its views late.

[lovia-react](https://github.com/cymoo/lovia-react) is the worked example:
React views styled with Tailwind and shadcn/ui, and a `--dev` flag that loads
them from Vite.

## Form controls

A view's form can take the page's own controls, so it looks like Settings
and follows the theme and palette. These class names are kept stable like
the rest of the documented surface; the page's other `lv-` classes are
internal.

| Class | On | Looks |
| --- | --- | --- |
| `lv-btn` | `<button>` | A button; add one of `lv-btn-primary` (filled), `lv-btn-danger` (red outline), `lv-btn-ghost` (quiet), and `lv-btn-sm` for the small size |
| `lv-input` | `<input>`, `<select>`, `<textarea>` | A full-width field; a select gets the page's chevron |
| `lv-switch` | `<button type="button" role="switch" aria-checked="true">` with `<span class="lv-switch-knob"></span>` inside | An on/off switch; it shows `aria-checked`, so set that when it flips |

```html
<input class="lv-input" placeholder="Name"> <button class="lv-btn lv-btn-primary lv-btn-sm">Save</button>
```

Each looks unavailable while `disabled`.

## Palettes

A palette is a whole set of colors a person can pick in Settings →
Appearance, next to lovia's own. Register its name in your script, and set
its [tokens](web-customizing.md#styling) in your stylesheet under
`data-lv-palette`, for light and for dark:

```js
lovia.registerPalette('folio', { label: 'Folio' });
```

```css
[data-lv-palette="folio"] {
  --lv-bg: #f7f3ea;
  --lv-accent: #a4471f;
  /* … */
}
[data-theme="dark"][data-lv-palette="folio"] {
  --lv-bg: #1c1915;
  --lv-accent: #e08a5c;
  /* … */
}
```

- The id takes a-z, 0-9 and `-`; `default` is lovia's own. The `label` is
  shown as given: translate it yourself (`lovia.state.lang`).
- The row appears once a palette is registered. Each palette's card is drawn
  in its own tokens, so write the selectors as above — on the attribute, not
  on `:root` or `html` — and the card shows your colors.
- While a palette is picked it decides the colors: Appearance's accent and
  background are not applied, and their rows say the palette sets them. Text
  size, font and width still apply.
- The pick is kept in the browser and applied before the first paint. A
  palette no longer registered (its extension removed) is not applied; the
  accent and background hold again, and the pick comes back with it.
- The function `registerPalette` returns removes the palette; the page goes
  back to lovia's colors if it was the one in use.
- A change of palette sends the [`theme` event](#events): redraw what you
  drew from the tokens.

## UI components

A tool result can render as UI — a sortable table, a KPI strip — instead of
text. The tool returns `ui_result(kind, props)`, and a renderer registered for
`kind` draws it inside the tool card, live and when the chat is reopened.

```python
from lovia import tool
from lovia.web import ui_result

@tool
def top_products(n: int = 10) -> str:
    """Best sellers, shown to the user as a table."""
    rows = query_top_products(n)
    return ui_result("table", {"columns": ["sku", "units"], "rows": rows})
```

Three kinds are built in: `table` (above, see [Tables](#tables)),
`chart` (see [Charts](#charts)), and `html`, a sandboxed page (see
[Pages](#pages)). The numbers in that table come straight from the
query; the model never writes them out.

The envelope is the tool's output, so the model sees the props as well. When
the call's own arguments already are the data (a presentational tool), pass
`from_args=True` — or a field name — instead of `props`, so the data isn't
echoed back a second time. Bulk data stays out of the model's context with
[`put_ui_data`](#bulk-data). An envelope longer than the call's output cap
(the tool's `max_output_chars`, else the Agent's `max_tool_output_chars`, 200K
characters by default) is not truncated: `ui_result` raises a `ToolError` the
model reads, saying to narrow the result or move the bulk to `put_ui_data`. An
envelope that still arrives cut (an older chat, an MCP server's result) shows
as a notice on the card, its text behind the Source toggle.

For a kind of your own — say `return ui_result("kpis", {"items": [...]})` —
write a renderer: a JS module loaded with `ChatUI(scripts=[...])`:

```js
// ui/kpis.js
window.lovia.registerRenderer('kpis', {
  render(el, props, ctx) {
    for (const item of props.items) {
      const card = document.createElement('div');
      card.className = 'kpi';
      card.textContent = `${item.label}: ${item.value}`; // never innerHTML
      el.append(card);
    }
    // Optionally return a cleanup function (observers, timers, chart instances).
  },
});
```

```python
app = create_app(agent, ui=ChatUI(assets="ui", scripts=["kpis.js"]))
```

The renderer gets the element to draw into, the props, and a context:

| `ctx` field | Description |
| --- | --- |
| `kind` | The kind being drawn |
| `theme` / `lang` | `'light'` or `'dark'`; the page's language code (`'en'`, `'zh'`, or one added through [`messages`](web-customizing.md#wording-and-languages)). On a theme switch the component is cleaned up and rendered again |
| `basePath` | The mount prefix, for requests to your own endpoints |
| `sessionId` / `callId` | The chat and the tool call the component belongs to |
| `live` | `true` when the result just arrived, `false` when a reopened chat replays it, e.g. to hold back something costly until a click |
| `send(text)` | Post a user message, e.g. from a "drill into March" button. It works only inside a real click or keypress, and returns `false` otherwise |

`render` may be async. If it throws, the card says so, and the raw output
stays behind the card's Source toggle. A kind with no renderer shows a notice
until one registers, so load order doesn't matter. Registering a kind again
replaces its renderer.

The chat's HTML export is a standalone file with no scripts, so `render`
can't draw there. Add a `snapshot(props, ctx)` that returns the component as
static HTML (sync or async; the same `ctx`, without `send`). The export
sanitizes it. Without a snapshot, the export shows the raw output. The
built-in table exports every row as a plain table, and the chart exports as
an SVG image.

```js
window.lovia.registerRenderer('kpis', {
  render(el, props, ctx) { /* … */ },
  snapshot(props) {
    const esc = (s) => String(s).replace(/[&<>"]/g, (c) => `&#${c.charCodeAt(0)};`);
    return props.items.map((i) => `<p><b>${esc(i.label)}</b>: ${esc(i.value)}</p>`).join('');
  },
});
```

!!! warning "Props are untrusted"
    Props come from the model, tools, MCP servers, or remote content. Write
    them with `textContent` (or sanitize with the page's `DOMPurify`), never
    as HTML.

Registering a built-in kind replaces it: your own `chart` renderer can draw
charts with another library. `examples/31_web_components.py` replaces the
built-in `table` with a version that adds an "Ask" button to each row, which
posts a follow-up through `ctx.send`.

### Bulk data

The envelope is part of the model's context, turn after turn. For a result
too big for that — a 10,000-row query — store the full props with the chat,
and put a preview in the envelope:

```python
from lovia import tool
from lovia.web import put_ui_data, ui_result

@tool
async def run_query(sql: str) -> str:
    """Run a read-only query and show the result as a table."""
    columns, rows = await db.fetch(sql)
    ref = await put_ui_data({"columns": columns, "rows": rows})
    preview = {"columns": columns, "rows": rows[:20], "row_count": len(rows)}
    return ui_result("table", preview, data=ref)
```

The model reads only the preview, so give it what it needs to talk about rows
it hasn't seen, such as a row count or totals. The page fetches the full props
from `GET /api/sessions/{id}/ui-data/{ref}`, behind the same auth as the rest
of the API, and hands them to the renderer. Any kind works this way, built-in
or your own, with no change to its renderer, and the HTML export draws the
full data too.

- The data lives as long as its chat: deleting the chat deletes it. If it is
  gone, the card shows a notice and then the preview (only the notice when
  the preview is `None`).
- Outside a `lovia web` run, such as a script or an eval, `put_ui_data`
  returns `None`, and the envelope is just the preview. Under
  `with keep_ui_data(store, session_id):` it keeps the data with that chat
  instead, as the server does: how a test checks the stored path (see
  [Testing a web app](testing.md#testing-a-web-app)).
- A stored value is limited to 8 MiB of JSON. Larger values raise a tool error,
  so the model can narrow the query.

### Wrapping a renderer

`window.lovia.getRenderer(kind)` returns the renderer registered for `kind` —
its `{ render, snapshot }` — or `undefined`, so one renderer can build on
another. The built-in renderers are registered before your scripts run. For
example, a compact kind of your own can be drawn by the built-in chart, live
and in the export:

```js
const chart = window.lovia.getRenderer('chart');
// {label, points: [[x, y], ...]} → an ECharts option.
const option = (p) => ({
  title: { text: p.label },
  dataset: { source: p.points },
  xAxis: { type: 'category' },
  yAxis: {},
  series: [{ type: 'line' }],
});

window.lovia.registerRenderer('trend', {
  render: (el, props, ctx) => chart.render(el, option(props), ctx),
  snapshot: (props, ctx) => chart.snapshot(option(props), ctx),
});
```

The renderer you get is the one registered at the time of the call, so a
wrapper may also replace the kind it wraps — re-register `chart` around the
built-in one, say — without calling itself.

#### Drawing in a view

A [view](#views) can draw with a renderer too: call its `render` with an
element and the props, and leave out `ctx`. The built-in `chart`, `table` and
`html` then draw with the page's theme and language, in the same card as in a
tool card — toolbar, downloads, full screen. A view isn't redrawn on a theme
switch, so draw again on `theme` for the chart to follow:

```js
lovia.registerView('signups', {
  title: 'Signups',
  async render(el) {
    const res = await lovia.fetch('/acme/signups');
    const option = await res.json(); // an ECharts option
    let stop;
    const draw = async () => {
      stop?.();
      el.replaceChildren();
      stop = await lovia.getRenderer('chart').render(el, option);
    };
    await draw();
    const off = lovia.on('theme', draw);
    return () => { off(); stop?.(); };
  },
});
```

The chart renderer sanitizes the option as it does a tool's: it keeps the
components it knows, drops what would fetch or open a link (`image://`
symbols, `url(…)` colors, `link`), and draws tooltips as rich text, not HTML.
Functions survive it, so a view's own option may use a `formatter` function.

### Charts

The `show_chart` tool draws interactive charts in the chat — line, bar, pie,
scatter, heatmap, candlestick, sankey and the other
[Apache ECharts](https://echarts.apache.org/) series types. The model writes an
ECharts option as the call's argument, and the card renders it, live and when
the chat is reopened. The default agent of `lovia web` has the tool; for your
own agent, add it: `tools=[show_chart]` (from `lovia.web`).
Any tool can produce a chart too: `return ui_result("chart", option)`, which
draws from real data without the model copying numbers (see
[UI components](#ui-components)). A tool that takes the option
from the model — say one that runs a query and puts the rows into the option's
`dataset` — checks it with `validate_chart_option(option)` first: it raises the
same tool errors as `show_chart`, so the model can fix the option and retry.

The chart's title is shown as the card's heading, above the chart, so it
never collides with the legend. A toolbar beside it (shown on hover)
downloads the chart as PNG or SVG (title included), downloads its data as CSV
(JSON for trees, sankeys and graphs, which have no table shape), and opens the
chart full screen.

Good to know:

- ECharts (about 1 MB, bundled) loads with the first chart, so chats without
  charts never fetch it.
- The chat's HTML export includes each chart as an SVG image.
- The option is sanitized before it is drawn. Images, links, the `graphic`
  and `toolbox` components, and HTML tooltips are removed, and so are series
  types that need code or map data (`custom`, `map`).
- For house conventions — preferred chart types, units, titles — write them
  into the instructions or a Skill. No code is needed.
- The palette and inks are CSS variables (`--lv-chart-1` … `--lv-chart-8`,
  `--lv-chart-text`, `--lv-chart-title`, `--lv-chart-axis`, `--lv-chart-grid`). Override
  them in the `head` block of
  [your own template](web-customizing.md) to match a brand.

### Tables

The `show_table` tool shows the user an interactive table instead of a
Markdown one: click a heading to sort (again to reverse, a third time to
restore the order), type to filter longer tables, and page through 20 rows at
a time. Numbers align right and sort as numbers. A toolbar copies the table
(tab-separated, ready to paste into a spreadsheet), downloads it as CSV, or
opens it full screen; both exports take the current view, filtered and sorted.
The chat's HTML export includes it as a plain table with every row.

The default agent of `lovia web` has the tool; for your own agent, add it:
`tools=[show_table]` (from `lovia.web`). The
more useful path is often a tool of your own that returns
`ui_result("table", {"title": ..., "columns": [...], "rows": [[...], ...]})`:
the rows come from your data — a query, an API — and the model never writes
the numbers out, which is faster, cheaper, and exact. Cells are strings,
numbers, booleans, or null, and values are shown as given. Keys the table
doesn't know are ignored, so the same props can carry extras meant for the
model, such as a total row count or the SQL that produced them. For a large
result, keep the rows out of the model's context with `put_ui_data`: the
model reads a preview, and the table shows every row (see
[Bulk data](#bulk-data)).

**Number formats.** A column given as `{"name": ..., "format": {...}}` shows
its numbers with `format`, the browser's `Intl.NumberFormat` options: `{}`
groups digits, `{"style": "percent"}` shows 0.25 as 25%, `{"style":
"currency", "currency": "USD"}`, `{"notation": "compact"}`,
`{"maximumFractionDigits": 1}` and so on. Only number cells change; options
the browser refuses leave them as given. Sorting, copying and CSV use the
numbers themselves, the filter matches either form, and the HTML export
shows the formatted one. The model can write columns this way in
`show_table` too.

**Row clicks.** A table a page script draws with
`lovia.getRenderer('table').render(el, props)` may carry `onRow(row, index)`
in its props: clicking a row, or Enter or Space on one reached with Tab,
calls it with the row's values and its position in `rows` (whatever the
sort or filter). A function can only come from a page script, so a table from
the model or a tool has none.

```js
lovia.getRenderer('table').render(el, {
  columns: ['city', { name: 'population', format: {} }],
  rows,
  onRow: (row) => lovia.openView(`cities/${row[0]}`),
});
```

### Pages

The `show_html` tool shows an interactive page inline: a calculator, a
simulation, a custom visualisation, anything a chart or table can't do. The
model writes a self-contained page, with inline CSS and JavaScript, and the
card runs it in a sandbox. The default agent of `lovia web` has the tool; for
your own agent, add it: `tools=[show_html]` (from `lovia.web`). A tool of your
own can return `ui_result("html", {"html": page, "title": ...})`.

What the page can and can't do:

- It can't reach the app or the network. It runs in an opaque origin (no
  cookies, storage, or access to the chat), and its policy blocks every
  request: no `fetch`, CDN scripts, web fonts, or remote images. Links don't
  navigate.
- It matches the chat's look through CSS variables: `var(--lv-ink)`,
  `var(--lv-surface)`, `var(--lv-border)`, `var(--lv-accent)`, `var(--lv-chart-1)` …
  `var(--lv-chart-8)`, in light and dark themes.
- A button can ask a follow-up as the user: `lovia.send("Break it down by
  region")`. This works only from a real click inside the page.
- The card grows with the page, up to most of the screen, and has full screen
  and an HTML download.
- When you reopen a chat, its pages wait for a click on **Run**, so a page
  stuck in a loop can't freeze the chat each time it opens. A theme switch
  reloads a page.
- The chat's HTML export has no scripts, so it shows the page's source
  instead.

## See also

- [Customizing the page](web-customizing.md) — template blocks, design tokens, `data-part`, wording
- [Chat bridges](web-bridges.md) — an extension that brings the assistant to a chat app
- `lovia/web/static/lovia.d.ts` — the types of `window.lovia`

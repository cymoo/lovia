# The page

Plain ES modules listed in `scripts`, no build step. The page reaches lovia
through `window.lovia`; its members are `lovia web contract`'s `api.members`,
typed in the project's `lovia.d.ts` (refresh it after upgrading lovia with
`lovia web init-ui . --types`).

## A view

```js
const { lovia } = window;

lovia.registerView('notes', {          // the extension's id
  title: 'Notes',
  nav: { icon: 'list' },               // a sidebar link; { pinned: false } puts it under More
  async render(el) {
    const draw = async () => {
      const res = await lovia.fetch('/ext/notes/notes');
      const items = await res.json();
      el.replaceChildren(...items.map((t) => {
        const li = document.createElement('li');
        li.textContent = t;            // text, never innerHTML: it is the model's words
        return li;
      }));
    };
    await draw();
    // Returned cleanup runs when the view closes.
    return lovia.on('lifecycle', ({ event }) => {
      if (event === 'open' || event === 'run_finished') draw();
    });
  },
});
```

A view registered under the extension's id also gets **Open** in Settings →
Extensions. `?view=<id>` in the URL opens it at start.

## Rules

- Call routes and the API with `lovia.fetch(path)`, never a bare `fetch`: it
  signs the request in and adds the path prefix. A URL the browser loads by
  itself (`<img src>`, a link) gets no sign-in: serve it from `static/`, or
  fetch it and show a blob URL; `lovia.url(path)` adds the prefix.
- On the `open` lifecycle event (a reconnect), read again what the view
  shows: missed events are not replayed.
- Style with the `--lv-` tokens (`var(--lv-ink)`, `var(--lv-muted)`,
  `var(--lv-border)`, `var(--lv-surface)`, `var(--lv-accent)`,
  `var(--lv-radius)`; the full list is the contract's `tokens`), so light,
  dark and Appearance follow. Start every class with the id (`notes-…`).
- List each stylesheet in `styles` so the view never draws unstyled.
- `lovia.preact` is there for a richer view; plain DOM is fine.
- `lovia.toast(text)` for a short notice. For text in the page's language,
  `lovia.addMessages(lang, strings)` once, then `lovia.t(key)`.

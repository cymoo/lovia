# Customizing the page

Keep your files in one directory and point `ChatUI(assets=...)` at it.
`lovia web init-ui ui` starts one: an `index.html` listing every block, a
`theme.css` listing every token with its default, and a type-checked
`extension.js` — all commented out, so the scaffold alone changes nothing —
plus `lovia.d.ts`, [its types](web-extensions.md#extension-scripts).

```text
ui/
├── index.html    # optional: extends the bundled page, fills its blocks
├── theme.css
├── logo.svg
├── favicon.png
└── acme.js
```

```python
from lovia.web import ChatUI, create_app

app = create_app(
    agent,
    title="Acme",
    ui=ChatUI(
        assets="ui",
        styles=["theme.css"],
        logo="logo.svg",
        favicon="favicon.png",
        scripts=["acme.js"],
    ),
)
```

lovia serves the directory at `<app>/ui/`. Every file in it is public except
templates (`*.html`) and dotfiles, and each load revalidates it, so an edit
shows on the next reload without a restart. Each name in `scripts`, `styles`,
`logo` and `favicon` is one of:

- a file in `assets` — `"theme.css"`;
- a path on the app — `"/brand/theme.css"`, for files you serve yourself; it
  keeps working under a [path prefix](web-security.md#serving-under-a-path-prefix);
- a URL — `"https://cdn.example.com/theme.css"`.

Beyond those files, you build on the page through a few public surfaces, each
with its own job:

| Surface | What it's for |
| --- | --- |
| [Template blocks](#template-blocks) | Your own markup at fixed places: links, a control by the composer, a notice |
| [Design tokens](#styling) | Colors, fonts, radii, shadows, spacing |
| [`data-theme` on `<html>`](#styling) | `"light"` or `"dark"`, the theme on screen: scoping your tokens and rules to one |
| [`data-part` attributes](#styling) | Targeting a region from your CSS: hiding or restyling it |
| [`data-i18n` keys](#wording-and-languages) | Wording and languages |
| [`window.lovia`](web-extensions.md#extension-scripts) | Your scripts; talking to the API |

Everything else — class names (the [form controls](web-extensions.md#form-controls)
aside), element ids, the JavaScript modules — is internal and may change
between releases. `lovia web contract` prints these
surfaces' names as JSON; [Stability](stability.md#covered) says which of them
1.0 keeps.

Two runnable examples put these together: `examples/32_web_branding.py` brands
the page (logo, tokens, blocks, wording, an added language), and
`examples/33_web_extensions.py` extends its behavior through `window.lovia`
(tool cards, events, actions).

## Template blocks

An `index.html` in `assets` replaces the page. Extend the bundled one and fill
only the blocks you need:

```html+jinja
{# ui/index.html #}
{% extends "lovia/index.html" %}

{% block sidebar_nav %}
<a href="/help" data-i18n="acme.help">Help center</a>
{% endblock %}

{% block welcome %}
{{ super() }}
<p class="acme-notice">Scheduled maintenance tonight at 22:00.</p>
{% endblock %}

{% block sidebar_footer %}
<a class="signout" href="/logout">Sign out</a>
{% endblock %}
```

| Block | Where it renders |
| --- | --- |
| `head` | End of `<head>`: meta tags, preloads |
| `sidebar_header` | Top of the sidebar; wraps the title (or `logo`), so filling it replaces both — a logo with a name beside it, say |
| `sidebar_nav` | End of the sidebar's navigation, under Scheduled runs: links of your own |
| `sidebar_footer` | Bottom of the sidebar, under Settings: a user menu, a sign-out link |
| `topbar_actions` | Start of the top bar's button group |
| `composer_actions` | In the composer's bar under the message, beside the attach button: a mode switch, a picker |
| `welcome` | The blank chat state's content; `{{ super() }}` keeps the default title, description and examples. The page restores it on "New chat" |
| `body_end` | After the app's script: scripts of your own |

A bare `<button>`, `<a>` or `<select>` placed directly in `topbar_actions` or
`composer_actions` draws like the page's own controls there: a quiet button in
the top bar, a chip in the composer. Give the element a class and it is yours
to style.

A block the page doesn't have (a typo such as `composr_actions`) would render
nowhere, so `create_app` refuses it with an error that lists the blocks. One
you add while the server runs is logged as a warning in the browser console.

Links in `sidebar_nav` draw like the bundled items, and the one to the open
[view](web-extensions.md#views) shows as current. Collapsed, the sidebar is a rail of icons:
a link with an `<svg>` in it stays there as its icon (give it a `title` for
the tooltip), one without waits for the full sidebar, as `sidebar_header`
and `sidebar_footer` do. To reference another file from `assets` in a template, use
`{{ url_for('ui-assets', path='banner.png').path }}` — it carries the path
prefix.

## Styling

The bundled `styles.css` sits in a cascade layer named `lovia`. Any rule in
your own stylesheet (outside a layer) beats every bundled rule, whatever the
selectors' specificity — no `!important` needed.

Retheme by overriding the design tokens at the top of `styles.css`. The colors
have a value per theme, so set yours for light and for dark. Because your
stylesheet sits outside the layer, a color you set on `:root` beats lovia's
dark value too, whatever the selectors' specificity: dark mode shows your
light color. Set
the rest (fonts, radii) on `:root`; the `theme.css` that `lovia web init-ui`
writes sorts every token into one or the other. `--lv-accent-hover`,
`--lv-accent-soft` and `--lv-accent-text` derive from `--lv-accent`, so a new
brand color is usually just `--lv-accent` — override a tint only when it needs
to differ:

```css
/* ui/theme.css */
[data-theme="light"] { --lv-accent: #6d28d9; }
[data-theme="dark"]  { --lv-accent: #a78bfa; }
:root { --lv-sans: "Inter", system-ui, sans-serif; --lv-radius: 8px; }
/* Not :root { --lv-accent: #6d28d9; } — dark mode would get it too. */
```

Your colors are where a person starts: an accent or background they pick in
Settings → Appearance beats them.

`data-theme` works on any element, not only `<html>`: inside an element with
`data-theme="light"` or `"dark"`, every token takes that theme's value, yours
included — a light preview in the dark page, say. The element gets no
background of its own; give it one from the tokens. Settings → Appearance's
accent and background tone are set on `<html>` and don't reach inside it.

| Tokens | What they set |
| --- | --- |
| `--lv-bg`, `--lv-surface`, `--lv-surface-2`, `--lv-surface-3`, `--lv-border`, `--lv-border-strong` | Canvas, panels, cards, hover, and their borders |
| `--lv-sidebar-surface`, `--lv-sidebar-edge`, `--lv-sidebar-hover`, `--lv-sidebar-active` | The sidebar's background, its dividing edge, and its rows on hover and when selected |
| `--lv-ink`, `--lv-ink-2`, `--lv-muted`, `--lv-muted-2` | Text, from primary to faint |
| `--lv-accent`, `--lv-accent-hover`, `--lv-accent-soft`, `--lv-accent-text` | The brand color and its tints (the last three derive from `--lv-accent`) |
| `--lv-on-accent` | Send icon on the filled accent button. Set this per theme if a custom accent needs a different foreground for contrast. |
| `--lv-user-surface`, `--lv-user-border`, `--lv-user-shadow` | The user's message bubble |
| `--lv-diagram-paper` | The light paper diagrams draw on, in both themes |
| `--lv-chart-1`, `--lv-chart-2`, `--lv-chart-3`, `--lv-chart-4`, `--lv-chart-5`, `--lv-chart-6`, `--lv-chart-7`, `--lv-chart-8` | Chart series colors |
| `--lv-chart-text`, `--lv-chart-title`, `--lv-chart-axis`, `--lv-chart-grid` | A chart's labels, title, axis lines and grid lines (they default to the ink and border tokens) |
| `--lv-code-keyword`, `--lv-code-string`, `--lv-code-number`, `--lv-code-title`, `--lv-code-attr`, `--lv-code-builtin`, `--lv-code-comment` | Syntax colors in code — messages, tool results, the file viewer: keywords and types, strings, numbers and literals, function and class names, attributes, built-ins, comments (by default `--lv-muted-2`). The rest takes the ink tokens; the chat's HTML export keeps colors of its own |
| `--lv-warn`, `--lv-warn-soft`, `--lv-warn-border`, `--lv-danger`, `--lv-danger-hover`, `--lv-danger-soft`, `--lv-danger-border`, `--lv-ok` | Status colors; `-soft` and `-border` are a warning's or an error's tinted fill and edge, `--lv-danger-hover` a danger button on hover |
| `--lv-shadow-xs`, `--lv-shadow-sm`, `--lv-shadow-md`, `--lv-shadow-lg` | Shadows, from a hairline lift to a floating panel's |
| `--lv-float-bg`, `--lv-float-border` | Menus and popovers: their frosted fill and edge |
| `--lv-sans`, `--lv-mono`, `--lv-serif` | Font stacks (`--lv-serif` is the message font when Settings → Appearance picks serif) |
| `--lv-radius-xs`, `--lv-radius-sm`, `--lv-radius`, `--lv-radius-lg`, `--lv-radius-xl` | Corner radii |
| `--lv-t-fast`, `--lv-t-med`, `--lv-t-slow`, `--lv-ease` | Transition durations and their easing curve |
| `--lv-sidebar-w`, `--lv-rail-w`, `--lv-topbar-h`, `--lv-content-w` | Sidebar width, its width collapsed to icons, the top bar's height, the transcript's reading width |
| `--lv-z-float` | The `z-index` of an [element of yours that floats over the page](web-writing-extensions.md#the-page) |

To target a region, select its `data-part`:

```css
[data-part="welcome"] { display: none; }                                  /* no welcome screen in a new chat */
[data-part="tool"][data-tool="read_process_output"] { display: none; }   /* hide one tool's cards */
[data-part="turn"][data-role="user"] { --lv-user-surface: var(--lv-accent-soft); } /* tinted user bubbles */
```

The page's own class names all start with `lv-` and its tokens with `--lv-`, so
a utility framework in your extension (Tailwind's `.table` or `--radius-sm`,
say) can't restyle the page by accident. The class names themselves stay
internal, the [form controls](web-extensions.md#form-controls) aside; select
regions by `data-part`.

The structural parts are [covered](stability.md#covered) by the 1.0 contract.
The finer ones follow the page's features and may be renamed or removed in
any release: `lovia web contract` lists them all, so a diff on upgrade shows
which.

| Region | Covered | May change |
| --- | --- | --- |
| Sidebar | `sidebar`, `sidebar-header`, `sidebar-nav`, `new-chat`, `sessions` | `sidebar-toggle`, `schedules`, `settings`, `update-tag` (beside Settings when a newer lovia is out; `lovia web` only), `extensions-tag` (there when an extension waits for a restart), `sessions-label`, `sessions-search` |
| Top bar | `topbar`, `topbar-actions` | `chat-title`, `origin` (on a branch: back to the chat it was branched from), `chat-schedules` (the schedules that continue this chat; shown when it has any), `parent` (in a subagent task's chat: back to the main chat), `chat-menu` (the open chat's pin / rename / branch / export / delete), `files-toggle` |
| Views | `view` (the container an open [view](web-extensions.md#views) draws in) | — |
| Conversation | `transcript`, `welcome`, `turn` (with `data-role="user"` or `"assistant"`), `tool` (with `data-tool="<tool name>"` and `data-status`: `running`, `awaiting` the user — a question — then `done` or `error`) | `activity` (a run of consecutive reasoning / tool steps folded under one summary line, which names the latest tool call while the run works; it stays folded unless the user opens it), `message-actions` (a message's [actions](web-extensions.md#message-actions); each button has `data-action="<id>"`), `files-changed` (the card at the end of a reply: the files its calls wrote) |
| Composer | `composer` | `todo-panel` (the plan line above the input: the agent's current step, opening to its [todo list](todo.md)), `task-approvals` (the approvals this chat's subagent tasks wait on, answered here), `mcp-pending` (the project's own MCP servers still to be turned on or off), `background-strip` (the line of text over the composer: how the chat's background work stands; it opens the Background tab), `read-only-note` (in a subagent task's chat: the line that stands where the message box does), `composer-tools` (the bar's left end: `attach` and the `composer_actions` block), `attach`, `agent-chip` (which agent a new chat uses; shown with more than one), `composer-end` (the bar's right end: the context ring, Stop and Send), `context-ring` |
| Elsewhere | In Settings, `language` (the language row) | `files-panel`, `background-list` (the panel's Background tab: the chat's tasks and commands) |

Hiding a tool's cards never hides an approval request: those render apart from
the card.

## Wording and languages

The UI ships English and Chinese. `ChatUI(messages=...)` changes its wording,
adds languages, and labels your own template's elements:

```python
ui = ChatUI(
    default_lang="zh",
    messages={
        "en": {"composer.placeholder": "Ask Acme anything…", "acme.help": "Help center"},
        "zh": {"composer.placeholder": "问问 Acme…", "acme.help": "帮助中心"},
        "ja": {"composer.placeholder": "何でも聞いてください…", "nav.newChat": "新しいチャット"},
    },
)
```

- Keys are the ones in `lovia/web/static/js/core/i18n/en.js` (`nav.newChat`,
  `composer.placeholder`, …). A key you set under one of the UI's own prefixes
  that the UI doesn't have — a typo, or a string a release renamed — is logged
  as a warning in the browser console. The UI's own key names are not part of
  the [1.0 contract](stability.md#covered): a release may rename one, and
  `lovia web contract` lists them so a diff on upgrade shows it.
- A language the UI doesn't ship (`ja` above) becomes selectable in Settings;
  a string it lacks falls back to English.
- Keys under a prefix of your own (`acme.help`) label your template's elements
  through `data-i18n` (text), `data-i18n-title`, `data-i18n-aria` and
  `data-i18n-placeholder`. The element's own text stays when the active
  language has no string for its key.
- `default_lang` applies until the user picks a language in Settings, where
  "Automatic" returns to it. To keep users on one language, set it and hide
  the picker: `[data-part="language"] { display: none; }`.
- A script ships its own strings with
  [`lovia.addMessages`](web-extensions.md#extension-scripts) instead.

## See also

- [Extending the page](web-extensions.md) — `window.lovia`: scripts, events, tool cards, views, UI components
- [Web server](web-server.md) — `create_app()` and its `ChatUI` options

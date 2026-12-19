// lovia.d.ts — types for `window.lovia`, the chat page's public extension API
// (web-extensions.md, "Extension scripts"). In an extension script:
//
//   // @ts-check
//   /// <reference path="./lovia.d.ts" />
//
// `lovia web init-ui DIR` copies this file into DIR beside its extension.js;
// `lovia web init-ui DIR --types` refreshes the copy. Every public type is declared here, prefixed `Lovia`, so the
// file stands on its own in a strict TypeScript project (tests/web/ts pins
// that). The implementation's JSDoc names these types, and tsc checks the
// implementation (js/core/lovia.js and the registries it re-exports) against
// them, so they cannot drift apart. No top-level import or export: this is a
// global declaration file.

interface LoviaState {
  /** The chat on screen; null for a new chat not saved yet. */
  readonly sessionId: string | null;
  /** The agent new messages go to. */
  readonly agent: string | null;
  readonly theme: 'light' | 'dark';
  /** The UI's language code: 'en', 'zh', or one added via ChatUI.messages. */
  readonly lang: string;
  /** A run is streaming into the chat. */
  readonly busy: boolean;
  /** The view on screen, as in the URL (`'exec'`, `'exec/perf'`); null on the chat. */
  readonly view: string | null;
  /**
   * The chat's directory: the open chat's, or the one a new chat starts in;
   * null where chats have none (or it isn't known yet).
   */
  readonly workspaceRoot: string | null;
  /** The permission mode the chat runs in; null when not known. */
  readonly mode: 'readonly' | 'coding' | 'trusted' | null;
  /** The model id the chat runs on; null when not known. */
  readonly model: string | null;
}

/** `lovia.on` event names and what each listener receives. */
interface LoviaEvents {
  /** Another chat is on screen (null: a new one); also when a new chat gets saved. */
  chat: { sessionId: string | null };
  /** A run began streaming into the chat: sent, or reattached after a reload. */
  'run-start': { sessionId: string | null };
  /**
   * The chat stopped streaming it: `done` (answered), `error`, `cancelled`
   * (stopped by the user), `detached` (the user switched chats, or the
   * connection dropped — the run may go on server-side), or `waiting` (it
   * suspended on an approval card; answering the card resumes it).
   */
  'run-end': {
    sessionId: string | null;
    status: 'done' | 'error' | 'cancelled' | 'detached' | 'waiting';
    /** The last answered leg's token usage, when the run answered. */
    usage: Record<string, number> | null;
  };
  theme: { theme: 'light' | 'dark' };
  /**
   * A field of `lovia.state` changed: the new snapshot. Changes made together
   * give one event, sent once the page's task is over — after the events
   * above that the change raised.
   */
  state: LoviaState;
  /**
   * An event of the server's lifecycle stream (`GET /api/events`; HTTP API
   * docs, "Lifecycle events"): its name and parsed payload, after the page's
   * own handling. A name you don't know may come: ignore it. `'open'` (data
   * null): the stream (re)connected, and what happened while it was down was
   * not sent. None come while the page polls instead.
   */
  lifecycle: { readonly event: string; readonly data: unknown };
}

/** What a renderer's `snapshot` (and a tool card's) gets beside the props. */
interface LoviaSnapshotContext {
  /** The component kind being drawn (a tool card draws under lovia's own). */
  readonly kind: string;
  readonly theme: 'light' | 'dark';
  /** The page's language code: 'en', 'zh', or one added via ChatUI.messages. */
  readonly lang: string;
  /** The mount prefix, for requests to the deployer's own endpoints. */
  readonly basePath: string;
  /** The chat the component belongs to. */
  readonly sessionId: string | null;
  /** The tool call the component belongs to. */
  readonly callId: string | null;
}

/** What a renderer's `render` (and a tool card's) gets beside the props. */
interface LoviaRenderContext extends LoviaSnapshotContext {
  /**
   * True when the result just arrived on the live stream, false when a
   * reopened chat replays it.
   */
  readonly live: boolean;
  /**
   * Post a user message, e.g. from a button. It works only inside a real
   * click or keypress, and returns false otherwise.
   */
  send(text: string): boolean;
}

/** Draws the UI component of one kind (`lovia.registerRenderer`). */
interface LoviaRenderer {
  /**
   * Draw the component into `el`. May be async; a returned function (or a
   * promise of one) is its cleanup, run before it draws again or goes away.
   * lovia always passes `ctx`; a script drawing a renderer itself (in a view,
   * through `getRenderer`) may leave it out, and the built-in ones then draw
   * with the page's theme and language.
   */
  render(
    el: HTMLElement,
    props: unknown,
    ctx?: LoviaRenderContext,
  ): void | (() => void) | Promise<void | (() => void)>;
  /**
   * Static HTML for the chat's HTML export — a standalone file, so no
   * script; the export sanitizes it. Without one, the export keeps the raw
   * output.
   */
  snapshot?(props: unknown, ctx: LoviaSnapshotContext): string | Promise<string>;
}

/** What a tool card sees of one call: a frozen copy, rebuilt on every change. */
interface LoviaToolInfo {
  readonly id: string;
  /**
   * This card's own key, unique in the page: tells apart calls that share an
   * `id` (some providers reuse them).
   */
  readonly key: number;
  readonly name: string;
  /** The parsed arguments; undefined when unparsable or too large to keep (over 256 KB). */
  readonly args: unknown;
  /** `awaiting`: the call waits for the user (a question). */
  readonly status: 'running' | 'awaiting' | 'done' | 'error';
  /** The output text; undefined until the call settles. */
  readonly result: string | undefined;
  readonly isError: boolean;
  readonly images: any[] | undefined;
  /**
   * How far the running call has got, as its tool last reported; null before
   * its first report and once the call has ended. Each report draws the card
   * again (at most four a second).
   */
  readonly progress: LoviaToolProgress | null;
}

/** A running call's latest progress (the `tool_call_progress` frame). */
interface LoviaToolProgress {
  /** Free text, possibly several lines (at most 16,384 characters). */
  readonly message: string;
  readonly progress: number | null;
  readonly total: number | null;
}

/** How a tool's card reads (`lovia.registerToolCard`): one field at least. */
interface LoviaToolCard {
  /**
   * One line in place of the card's `name(args)`; null or undefined hands
   * over to the `'*'` card, then lovia's own line, then `name(args)`.
   */
  summary?(tool: LoviaToolInfo): string | null | undefined;
  /**
   * Draw the card's body; called again on every change, after the previous
   * call's cleanup. May return a cleanup function (or a promise of one).
   */
  render?(
    el: HTMLElement,
    tool: LoviaToolInfo,
    ctx: LoviaRenderContext,
  ): void | (() => void) | Promise<void | (() => void)>;
  /** Static HTML for the chat's HTML export. */
  snapshot?(tool: LoviaToolInfo, ctx: LoviaSnapshotContext): string | Promise<string>;
}

/** A page shown in the main area in place of the chat (`lovia.registerView`). */
interface LoviaView {
  /** The title in the top bar while the view is open. */
  title?: string;
  /**
   * A link to the view in the sidebar, after the page's own items and the
   * template's. `label` defaults to `title`; `icon` is SVG markup, text such
   * as an emoji, or a built-in icon name (a lower-case word that names none
   * throws, listing them) — an item without one is left out of the collapsed
   * sidebar.
   *
   * The sidebar holds three such links; with more, two show and the rest
   * wait under "More". `pinned: false` starts the view under "More" however
   * few there are (a page opened once in a while). The user's own pick, kept
   * in the browser, decides after that.
   */
  nav?: { icon?: string; label?: string; pinned?: boolean };
  /**
   * Draw the view into `el`, on each opening and each change of its path.
   * May be async. A returned function is called before the view closes,
   * is replaced, or draws again. The view isn't redrawn on a theme switch:
   * listen for `theme` if it needs to follow.
   */
  render(el: HTMLElement, ctx: LoviaViewContext): void | (() => void) | Promise<void | (() => void)>;
}

interface LoviaViewContext {
  /** What follows the id in `?view=<id>/<path>`; '' when nothing does. */
  readonly path: string;
}

/** A message in the chat on screen, as a message action sees it. */
interface LoviaMessageRef {
  readonly sessionId: string | null;
  /**
   * The user message's id, `"<run_id>:<n>"`, stable across reloads and
   * rewinds; a reply carries the ref of the user message it answers. null
   * until the server names the message (when its run finishes), or when the
   * chat's store keeps no checkpoints.
   */
  readonly ref: string | null;
  /**
   * Where the message is in the chat's record, for `openChat(id, { entry })`:
   * a user message's own entry, a reply's first answer. null while `ref` is,
   * and on a reply with no answer in it.
   */
  readonly entry: LoviaEntryAt | null;
  readonly role: 'user' | 'assistant';
  /** The message as Markdown (what copy puts on the clipboard). */
  readonly text: string;
}

/**
 * An entry of a chat's record, for `openChat(id, { entry })`: its run's id
 * and its place in that run's own entries. A tool can name its own from its
 * RunContext; a search hit (`GET /api/sessions?q=`) and a message action's
 * `msg` carry one. It never names another message: a rewind cuts runs, it
 * never renumbers them.
 */
interface LoviaEntryAt {
  readonly run: string;
  readonly index: number;
}

/** A button in a message's footer, beside copy (`lovia.registerMessageAction`). */
interface LoviaMessageAction {
  /** The tooltip and accessible name. */
  label: string;
  /**
   * SVG markup, text such as an emoji, or a built-in icon name; the label
   * when absent. A lower-case word that names no built-in icon throws,
   * listing them.
   */
  icon?: string;
  /** Whether `msg` shows the action (default: every message), e.g. `m => m.ref !== null`. */
  when?(msg: LoviaMessageRef): boolean;
  /** Draw the button pressed (`aria-pressed`), e.g. a rating already given. */
  pressed?(msg: LoviaMessageRef): boolean;
  /** Called on a click; the button is disabled until it settles. A thrown error is toasted. */
  run(msg: LoviaMessageRef): void | Promise<void>;
}

/** A slash command of the composer: `/name`, optionally with text after it. */
interface LoviaCommand {
  /** One line, shown beside the name in the `/` menu. */
  description: string;
  /**
   * What goes after the name — a placeholder such as "New title". With one,
   * picking the command from the menu leaves `/name ` to finish and send;
   * without, it runs on the pick, leaving any text after the name in the
   * composer — and a message with more after the name is sent as a
   * message, not run.
   */
  argument?: string;
  /** Whether the command is offered now (default: always). */
  when?(): boolean;
  /**
   * `args` is the text after the name, trimmed; `sessionId` is null in a new
   * chat. A thrown error is toasted.
   */
  run(ctx: { readonly args: string; readonly sessionId: string | null }): void | Promise<void>;
}

/** A Preact element, as `html` and `h` make it. */
type LoviaVNode = { readonly type: unknown; readonly props: object };
/** What a component returns and `render` draws. */
type LoviaChild = LoviaVNode | string | number | boolean | null | undefined | LoviaChild[];
/** What `createContext` makes: put `Provider` in a template, read it with `useContext`. */
type LoviaContext<T> = { readonly Provider: unknown; readonly Consumer: unknown; readonly __value?: T };
type LoviaEffect = () => void | (() => void);

/**
 * The page's own Preact (11) and htm, for function components in views,
 * renderers and cards: the copy the page runs, with no import map and no
 * second download. What each member does is Preact's.
 */
interface LoviaPreact {
  /** JSX-like templates in plain JS: html`<div class="x">${child}</div>`. */
  html(strings: TemplateStringsArray, ...values: unknown[]): LoviaChild;
  h(type: unknown, props: Record<string, unknown> | null, ...children: unknown[]): LoviaVNode;
  /** Draw `vnode` into `parent`; `render(null, parent)` unmounts it, running its effects' cleanups. */
  render(vnode: LoviaChild, parent: Element): void;
  readonly Fragment: unknown;
  createContext<T>(defaultValue: T): LoviaContext<T>;
  createRef<T = unknown>(): { current: T | null };
  createPortal(vnode: LoviaChild, container: Element): LoviaVNode;
  useState<S>(initial: S | (() => S)): [S, (value: S | ((prev: S) => S)) => void];
  useReducer<S, A>(reducer: (state: S, action: A) => S, initial: S): [S, (action: A) => void];
  useEffect(effect: LoviaEffect, deps?: readonly unknown[]): void;
  useLayoutEffect(effect: LoviaEffect, deps?: readonly unknown[]): void;
  useRef<T>(initial: T): { current: T };
  useMemo<T>(factory: () => T, deps: readonly unknown[]): T;
  useCallback<F extends (...args: never[]) => unknown>(fn: F, deps: readonly unknown[]): F;
  useContext<T>(context: LoviaContext<T>): T;
  useId(): string;
}

interface LoviaApi {
  /** The lovia version serving the page, for feature checks. */
  readonly version: string;
  /**
   * Settles once the app's start is over: the page is wired up, the first
   * chat-list request and the chat in the URL have loaded or failed, and the
   * view in the URL is open. Pending
   * if the page finds the user signed out. Don't await it at a script's top
   * level: the page waits for your script before it starts.
   */
  readonly ready: Promise<void>;
  /**
   * A frozen snapshot of the page's state; read it again for the current
   * one. The same object while no field changed.
   */
  readonly state: LoviaState;
  /** Listen for an event; returns a function that stops listening. */
  on<E extends keyof LoviaEvents>(event: E, fn: (payload: LoviaEvents[E]) => void): () => void;

  // Every register* call, and provideContext, returns a function that undoes
  // it. Undoing brings back what it replaced under the same key (a built-in
  // renderer, an earlier view), whatever order the undos come in. A field the
  // call doesn't know throws a TypeError naming it; what it keeps is a frozen
  // shallow copy of the object.

  /**
   * Draw the UI component `kind` that tools return with `ui_result(kind, …)`
   * (a lower-case letter, then up to 63 of a-z, 0-9, '_', '.', '-'), or
   * replace the renderer under it — a built-in included. Kinds starting with
   * `lovia.` are reserved.
   */
  registerRenderer(kind: string, renderer: LoviaRenderer): () => void;
  /**
   * The renderer registered for `kind` right now (the frozen copy kept), e.g.
   * to wrap a built-in one; undefined when there is none.
   */
  getRenderer(kind: string): Readonly<LoviaRenderer> | undefined;
  /** Change how tool `name`'s cards (or, with '*', every other tool's) read. */
  registerToolCard(name: string, card: LoviaToolCard): () => void;
  /** Add a button to messages' footers, or replace the one under `id`. */
  registerMessageAction(id: string, action: LoviaMessageAction): () => void;
  /** Draw every message's actions again, after the state their `when` or `pressed` read changed. */
  refreshMessageActions(): void;
  /**
   * Add the slash command `/name` (a lower-case letter, then a-z, 0-9 and
   * '-'), or replace the one under it — a built-in included. A message that
   * starts with it runs the command in the page and is not sent.
   */
  registerCommand(name: string, command: LoviaCommand): () => void;
  /**
   * Add view `id` (a-z, 0-9 and '-'; ids starting with `lovia` are
   * reserved), or replace the one under it. Plain links open it:
   * `<a href="?view=id">`. An open view whose id is left with nothing closes.
   */
  registerView(id: string, view: LoviaView): () => void;
  /**
   * Offer palette `id` (a-z, 0-9 and '-'; not `default`) in Settings →
   * Appearance. Its colours are your stylesheet's, setting the tokens under
   * `[data-lv-palette="id"]` and `[data-theme="dark"][data-lv-palette="id"]`.
   * While it is picked it decides the colours: the Accent and Background
   * choices are not applied.
   */
  registerPalette(id: string, palette: { label: string }): () => void;
  /** Show view `'id'`, or `'id/path'` (its `ctx.path`). The chat stays current underneath. */
  openView(target: string): void;
  /** Back to the chat, as it was. */
  closeView(): void;
  /**
   * Add `key` to the client context each run starts with: `fn()` is read when
   * a message (or a new schedule) is sent, and reaches the server's
   * `create_app(run_deps=...)` as `trigger.client_context[key]`. Return
   * JSON-serializable data; undefined leaves the key out. UI state only — the
   * browser controls it, so it is no proof of who the user is.
   */
  provideContext(key: string, fn: () => unknown): () => void;

  /** Send `text` as the user (queued for the next turn while a run streams). */
  send(text: string): void;
  /** Put `text` in the composer for the user to edit and send. */
  setDraft(text: string): void;
  /** Show a new, empty chat (closing any view). */
  newChat(): void;
  /**
   * Show chat `id` (closing any view). With `entry`, at that message:
   * earlier history loads until it is drawn, it scrolls into view and
   * flashes once. An entry the chat no longer has (rewound, or its run not
   * finished) just opens the chat. A malformed entry throws a TypeError.
   * With `latest`, at its end, where a card waiting for the user is, and
   * following new output: for the chat already on screen, which otherwise
   * stays where the reader left it (any other opens there anyway). Ignored
   * with `entry`.
   */
  openChat(id: string, opts?: { entry?: LoviaEntryAt; latest?: boolean }): Promise<void>;
  /**
   * A transient notification. `timeout` is 1–2147483647 ms, or 0 to stay
   * until clicked (anything else throws a TypeError);
   * `action` adds a button that runs it and dismisses the notice.
   */
  toast(
    text: string,
    opts?: {
      type?: 'info' | 'error';
      timeout?: number;
      action?: { label: string; run: () => void };
    },
  ): void;

  /** `fetch` for an app route: `path` (starting with '/') gets the mount prefix, and a 401 the page's sign-in handling. */
  fetch(path: string, init?: RequestInit): Promise<Response>;
  /** The URL of an app path (starting with '/'), mount prefix included: for `<img src>`, `EventSource`, links. */
  url(path: string): string;
  /** A UI string in the page's language (`{name}` placeholders from `params`). */
  t(key: string, params?: Record<string, string | number>): string;
  /**
   * Add UI strings for `lang`, or override the page's, as `ChatUI.messages`
   * does — but it adds no language: strings for one the page doesn't have
   * are kept, never shown. Marked labels (`data-i18n`) of these keys follow
   * at once; other text drawn already keeps its words, so call it at your
   * script's top level. Returns a function that takes the strings away.
   */
  addMessages(lang: string, strings: Readonly<Record<string, string>>): () => void;
  /** The page's Preact and htm, for function components (see `LoviaPreact`). */
  readonly preact: LoviaPreact;
}

interface Window {
  /** The chat page's public extension API. */
  lovia: LoviaApi;
}

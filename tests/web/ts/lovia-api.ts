/// <reference path="../../../lovia/web/static/lovia.d.ts" />
// lovia.d.ts as a strict TypeScript project sees it (tsconfig.json beside
// this file): every member used with a well-typed argument, and a
// `@ts-expect-error` per public type proving a wrong field is rejected — so
// none of them has collapsed to `any`.

export {};

const lovia: LoviaApi = window.lovia;

const state: LoviaState = lovia.state;
const id: string | null = state.sessionId;
// @ts-expect-error — no such field
void state.sessionID;

const version: string = lovia.version;
void version;
void lovia.ready.then(() => undefined);

const offChat = lovia.on('chat', (e) => void e.sessionId);
// @ts-expect-error — removed: `state` carries the agent
lovia.on('agent', () => undefined);
lovia.on('run-start', (e) => void e.sessionId);
lovia.on('run-end', (e) => {
  const status: 'done' | 'error' | 'cancelled' | 'detached' | 'waiting' = e.status;
  void [status, e.usage?.total_tokens];
});
lovia.on('theme', (e) => void e.theme);
lovia.on('state', (s: LoviaState) => {
  const mode: 'readonly' | 'coding' | 'trusted' | null = s.mode;
  const root: string | null = s.workspaceRoot;
  const model: string | null = s.model;
  void [mode, root, model];
});
lovia.on('lifecycle', ({ event, data }) => {
  const name: string = event;
  void [name, data];
  // @ts-expect-error — the payload's shape is the HTTP API docs', not declared
  void data.session_id;
});
offChat();
const offStrings: () => void = lovia.addMessages('en', { 'acme.hi': 'Hi {name}' });
offStrings();
// @ts-expect-error — strings only
lovia.addMessages('en', { 'acme.n': 1 });
// @ts-expect-error — not an event (renamed to 'chat')
lovia.on('session', () => {});
// @ts-expect-error — the chat event carries sessionId, not id
lovia.on('chat', (e) => void e.id);

// ---- Renderers ----------------------------------------------------------

const kpis: LoviaRenderer = {
  render(el: HTMLElement, props: unknown, ctx: LoviaRenderContext) {
    el.textContent = `${ctx.kind} ${ctx.theme} ${ctx.lang} ${ctx.basePath} ${ctx.callId}`;
    if (ctx.live) ctx.send(String(props));
    return () => el.replaceChildren();
  },
  snapshot: async (_props: unknown, ctx: LoviaSnapshotContext) => `<p>${ctx.sessionId}</p>`,
};
const offKpis: () => void = lovia.registerRenderer('kpis', kpis);
offKpis();
const chart = lovia.getRenderer('chart');
if (chart) lovia.registerRenderer('trend', { render: (el, p, ctx) => chart.render(el, p, ctx) });
// A view draws with one itself, without a context.
lovia.registerView('trend', { render: (el) => chart?.render(el, { series: [] }) });
// The frozen copy getRenderer hands back still registers as a renderer.
const wrapped: LoviaRenderer | undefined = chart;
if (wrapped) lovia.registerRenderer('chart', wrapped);
// @ts-expect-error — and it can't be written to
if (chart) chart.snapshot = undefined;
// @ts-expect-error — a typo of `snapshot`
lovia.registerRenderer('kpis', { render() {}, snapshop: () => '' });
// @ts-expect-error — a snapshot context has no send
lovia.registerRenderer('kpis', { render() {}, snapshot: (_p, ctx) => String(ctx.send('x')) });

// ---- Tool cards ---------------------------------------------------------

const card: LoviaToolCard = {
  summary: (tool: LoviaToolInfo) => (tool.status === 'done' ? `Done ${tool.name}` : null),
  render(el, tool, ctx) {
    el.textContent = `${tool.id} ${tool.key} ${tool.result ?? ''} ${tool.isError} ${ctx.live}`;
    void [tool.args, tool.images];
    // A running call's whole progress: every line of its message.
    const progress: LoviaToolProgress | null = tool.progress;
    if (progress) {
      const share = progress.total ? (progress.progress ?? 0) / progress.total : null;
      el.textContent += `\n${progress.message}${share === null ? '' : ` ${share}`}`;
    }
  },
  snapshot: (tool) => tool.name,
};
// @ts-expect-error — progress is read-only
lovia.registerToolCard('ro', { summary: (t) => ((t.progress = null), null) });
lovia.registerToolCard('*', card);
// @ts-expect-error — a typo of `summary`
lovia.registerToolCard('search', { summery: () => 'x' });
// @ts-expect-error — no such status
lovia.registerToolCard('search', { summary: (t) => (t.status === 'failed' ? 'x' : null) });

// ---- Message actions ----------------------------------------------------

const rate: LoviaMessageAction = {
  label: 'Good answer',
  icon: '👍',
  when: (msg: LoviaMessageRef) => msg.role === 'assistant' && msg.ref !== null,
  pressed: (msg) => msg.text === '',
  run: async (msg) => void msg.sessionId,
};
lovia.registerMessageAction('rate-up', rate);
lovia.registerMessageAction('open-here', {
  label: 'Open here',
  when: (msg) => msg.entry !== null,
  run: (msg) => (msg.sessionId && msg.entry ? lovia.openChat(msg.sessionId, { entry: msg.entry }) : undefined),
});
lovia.refreshMessageActions();
// @ts-expect-error — a typo of `label`
lovia.registerMessageAction('x', { lable: 'X', run() {} });
// @ts-expect-error — role is 'user' | 'assistant'
lovia.registerMessageAction('x', { label: 'X', when: (m) => m.role === 'system', run() {} });

// ---- Commands -----------------------------------------------------------

const ticket: LoviaCommand = {
  description: 'Open a ticket',
  argument: 'Subject',
  when: () => lovia.state.sessionId !== null,
  run: ({ args, sessionId }) => void [args, sessionId],
};
lovia.registerCommand('ticket', ticket);
// @ts-expect-error — a typo of `description`
lovia.registerCommand('x', { descripton: 'X', run() {} });
// @ts-expect-error — the context has no `text`
lovia.registerCommand('x', { description: 'X', run: (ctx) => void ctx.text });

// ---- Views --------------------------------------------------------------

const dashboard: LoviaView = {
  title: 'Dashboard',
  nav: { icon: 'braces', label: 'Stats' },
  async render(el: HTMLElement, ctx: LoviaViewContext) {
    el.textContent = ctx.path;
    return () => el.replaceChildren();
  },
};
lovia.registerView('dashboard', dashboard);
lovia.openView('dashboard/week');
lovia.closeView();
// @ts-expect-error — a typo of `title`
lovia.registerView('x', { titel: 'X', render() {} });
// @ts-expect-error — the view context has only `path`
lovia.registerView('x', { render: (_el, ctx) => void ctx.query });

// ---- Preact ----------------------------------------------------------------

const { html, render, useState, useEffect, useContext, createContext } = lovia.preact;
const Theme = createContext('light');
function Counter({ start }: { start: number }) {
  const [n, setN] = useState(start);
  const theme: string = useContext(Theme);
  useEffect(() => () => setN(0), []);
  return html`<button class=${theme} onClick=${() => setN((m) => m + 1)}>${n}</button>`;
}
lovia.registerView('counter', {
  title: 'Counter',
  render(el) {
    render(html`<${Theme.Provider} value="dark"><${Counter} start=${1} /><//>`, el);
    return () => render(null, el);
  },
});
// @ts-expect-error — a state setter takes the state's type
useState(1)[1]('x');
// @ts-expect-error — class components are not offered
void lovia.preact.Component;

// ---- The rest -----------------------------------------------------------

lovia.provideContext('kb', () => ({ id }));
lovia.send('hi');
lovia.setDraft('draft');
lovia.newChat();
void lovia.openChat('s1');
const entry: LoviaEntryAt = { run: 'r1', index: 3 };
void lovia.openChat('s1', { entry });
void lovia.openChat('s1', { latest: true });
// @ts-expect-error — an entry names its run and its place there
void lovia.openChat('s1', { entry: 'r1:3' });
lovia.toast('Saved', { type: 'info', timeout: 0, action: { label: 'Undo', run: () => {} } });
void lovia.fetch('/acme', { method: 'POST' }).then((res: Response) => res.ok);
const url: string = lovia.url('/acme/logo.png');
const text: string = lovia.t('acme.help', { n: 1 });
void [url, text];
// @ts-expect-error — renamed to openChat
void lovia.openSession('s1');
// @ts-expect-error — renamed to registerToolCard
lovia.registerToolView('*', card);
// @ts-expect-error — no such toast type
lovia.toast('x', { type: 'warning' });

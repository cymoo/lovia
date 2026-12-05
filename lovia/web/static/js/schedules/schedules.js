// schedules.js — the Scheduled runs page, lovia's own view (views.js):
// `?view=lovia-schedules` lists the schedules, `?view=lovia-schedules/<id>`
// shows one with its history. Creating and editing happen in a dialog over
// the page. Design: docs/design/web-schedules.md.
//
// The page re-reads on the `runs-changed` store event (relayed from the
// /api/events stream by run-watch.js), so a firing schedule shows a live
// "running" state that settles into its outcome by itself. This module loads
// and draws; the pages are schedules-view.js's, the form
// schedule-form-view.js's, what they say schedules-model.js's.
//
// Late answers: a draw that lands after its view was left draws nothing,
// nor does one begun before the newest drawn (an older list landing last).
import { render } from '../../vendor/preact.js';
import { api } from '../core/api.js';
import { t } from '../core/i18n.js';
import { store } from '../core/store.js';
import { openView, registerBuiltinView } from '../core/views.js';
import { workspaceName, workspacesOn } from '../core/workspaces.js';
import { modeLabel } from '../chat/composer/workspace-mode.js';
import { glyph } from '../ui/glyph.js';
import { html } from '../ui/preact-html.js';
import { HISTORY_PAGE, VIEW, byChat, chipView, firingOf, nextLimit } from './schedules-model.js';
import { ListPage, SchedulePage } from './schedules-view.js';

/**
 * @typedef {import('./schedules-model.js').Row} Row
 * @typedef {import('./schedules-view.js').Data} Data
 */

/** @returns {Promise<Data>} */
async function load() {
  const [rows, runs] = await Promise.all([
    api.listSchedules(),
    api.listRuns().catch(() => []),
  ]);
  return { rows, firing: firingOf(runs) };
}

/** What the pages read from the rest of the app. @returns {import('./schedules-model.js').Env} */
function env() {
  return { workspacesOn: workspacesOn(), workspaceName, modeLabel, agents: store.agents.length };
}

/** @param {HTMLElement} root @param {{ path: string }} ctx */
function renderView(root, { path }) {
  const id = path || null;
  let alive = true;
  let limit = HISTORY_PAGE;
  let timer = 0;
  let asked = 0; // loads begun
  let shown = 0; // the newest load drawn

  async function draw() {
    const mine = ++asked;
    // Still worth drawing: this view is open, and nothing newer is drawn.
    const current = () => alive && mine > shown;
    let data;
    try {
      data = await load();
    } catch {
      if (alive && !root.childElementCount) {
        render(html`<p class="lv-sched-muted lv-sched-page">${t('sched.loadFailed')}</p>`, root);
      }
      return;
    }
    if (!current()) return;
    if (!id) {
      shown = mine;
      render(html`<${ListPage} data=${data} env=${env()} refresh=${refresh} />`, root);
      return;
    }
    const s = data.rows.find((r) => r.id === id);
    if (!s) {
      openView(VIEW); // deleted, here or elsewhere
      return;
    }
    const history = await api.scheduleRuns(id, { limit }).catch(() => null);
    if (!current()) return;
    shown = mine;
    const more = () => {
      limit = nextLimit(limit);
      refresh();
    };
    render(
      html`
        <${SchedulePage}
          s=${s}
          data=${data}
          env=${env()}
          history=${history}
          limit=${limit}
          refresh=${refresh}
          more=${more}
        />
      `,
      root,
    );
  }
  function refresh() {
    clearTimeout(timer);
    timer = setTimeout(draw, 150); // coalesce event bursts
  }

  const offRuns = store.on('runs-changed', refresh);
  const offSaved = store.on('schedules-changed', refresh);
  draw();
  return () => {
    alive = false;
    clearTimeout(timer);
    offRuns();
    offSaved();
    render(null, root);
  };
}

// ---- the open chat's schedules (top bar) ----------------------------------------

/** chat id → the schedules that continue it. @type {Map<string, Row[]>} */
let _byChat = new Map();
let _chipTimer = 0;

function drawChatChip() {
  const btn = /** @type {HTMLButtonElement | null} */ (document.getElementById('chat-schedules-btn'));
  if (!btn) return;
  const chip = chipView((store.sessionId && _byChat.get(store.sessionId)) || []);
  btn.hidden = !chip;
  if (!chip) return;
  // The button is the chip's own (index.html leaves it empty).
  render(
    html`
      ${glyph('clock', 14)}
      <span>${chip.text}</span>
    `,
    btn,
  );
  btn.title = t('sched.chatCountTitle');
  btn.onclick = () => openView(chip.target);
}

async function loadChatSchedules() {
  try {
    _byChat = byChat(await api.listSchedules());
  } catch {
    return; // keep what the chip showed
  }
  drawChatChip();
}

function reloadChatSchedulesSoon() {
  clearTimeout(_chipTimer);
  _chipTimer = setTimeout(loadChatSchedules, 300);
}

/** Serve the page: on a server with scheduling (main.js, from /api/info). */
export function enableSchedules() {
  registerBuiltinView(VIEW, {
    get title() {
      return t('sched.title');
    },
    render: renderView,
  });
  document.getElementById('schedules-btn')?.classList.remove('lv-hidden');
  store.on('session-id', drawChatChip);
  store.on('schedules-changed', reloadChatSchedulesSoon);
  // A schedule_run approved in a chat shows up once its run ends.
  store.on('runs-changed', reloadChatSchedulesSoon);
  loadChatSchedules();
}

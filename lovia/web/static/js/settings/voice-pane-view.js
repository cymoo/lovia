// voice-pane-view.js — Settings → Voice input: where a recorded take goes to
// become text (the `voice` section of config.json), and a one-sentence test
// through the same route the composer uses. Drawn with Preact; what it
// decides is voice-pane.js's.
//
// The two lists save as they are picked; the typed fields — a custom
// endpoint's address and key, the model — have a Save, at the foot. Saves
// go one at a time, in the order made. A save that succeeds draws the pane
// anew from what was saved; one that fails leaves the form as typed, to
// correct and retry.
import { render } from '../../vendor/preact.js';
import { useLayoutEffect, useRef, useState } from '../../vendor/preact-hooks.js';
import { api } from '../core/api.js';
import { t } from '../core/i18n.js';
import { toast } from '../ui/toast.js';
import {
  Field,
  GhostButton,
  Notice,
  ReadOnlyNotice,
  Select,
  TextInput,
  cls,
  message,
} from '../ui/form-view.js';
import { html } from '../ui/preact-html.js';
import { cfg, loadConfig, nextFieldId } from './model-config.js';
import { saveQueue } from './save-queue.js';
import {
  CUSTOM,
  OFF,
  connectionOptions,
  languageOptions,
  pickBody,
  saveBody,
  sentTo,
  storedConnection,
  transcribers,
  voiceDirty,
} from './voice-pane.js';
import { SILENCE_DB, captureBlocked, startCapture, toWav } from '../chat/voice/voice-recorder.js';

/** @typedef {import('./voice-pane.js').KeyMode} KeyMode */

function VoicePane() {
  const [config, setConfig] = useState(cfg);
  const [failed, setFailed] = useState(/** @type {string | null} */ (null));
  const [drawn, setDrawn] = useState(0);
  useLayoutEffect(() => {
    if (!cfg()) loadConfig().then(() => setConfig(cfg()), (err) => setFailed(message(err)));
  }, []);
  if (!config && failed) return html`<div class="lv-cfg-error">${failed}</div>`;
  if (!config) return null;
  const redraw = () => {
    setConfig(cfg());
    setDrawn((n) => n + 1);
  };
  return html`
    <${VoiceForm}
      key=${drawn}
      config=${config}
      redraw=${redraw}
    />
  `;
}

/** @param {{ config: any, redraw: () => void }} props */
function VoiceForm({ config: c, redraw }) {
  const voice = c.voice;
  const stored = storedConnection(voice);
  const off = !c.writable;
  const [ids] = useState(() => ({
    where: nextFieldId(),
    baseUrl: nextFieldId(),
    model: nextFieldId(),
    language: nextFieldId(),
  }));
  // What the list shows, and the pick the rest of the form was last drawn
  // for: a pick that saves itself draws the form once it is saved.
  const [mode, setMode] = useState(stored);
  const [synced, setSynced] = useState(stored);
  const modeNow = useRef(stored);
  const [baseUrl, setBaseUrl] = useState(voice.base_url ?? '');
  const [keyMode, setKeyMode] = useState(/** @type {KeyMode} */ (voice.api_key.set ? 'keep' : 'edit'));
  const [key, setKey] = useState('');
  const [model, setModel] = useState(voice.model ?? '');
  const [language, setLanguage] = useState(voice.language ?? OFF);
  // Held still while it saves: the redraw would drop newer edits.
  const [inert, setInert] = useState(false);
  const [sending, setSending] = useState(false);
  const [known, setKnown] = useState(/** @type {string[]} */ ([]));
  const fields = {
    baseUrl: useRef(/** @type {HTMLInputElement | null} */ (null)),
    key: useRef(/** @type {HTMLInputElement | null} */ (null)),
    model: useRef(/** @type {HTMLInputElement | null} */ (null)),
  };
  const focusKey = useRef(false);
  /** The models each borrowed connection lists, asked once. @type {import('../../vendor/preact-hooks.js').Ref<Map<string, Promise<string[]>>>} */
  const listed = useRef(new Map());

  // The model field's suggestions: what the borrowed connection lists. An
  // endpoint that lists none just leaves the field free-form.
  async function suggest() {
    const id = modeNow.current;
    setKnown([]);
    if (id === OFF || id === CUSTOM) return;
    if (!listed.current.has(id)) {
      listed.current.set(
        id,
        api.testConnection({ profile_id: id }).then(
          (res) => transcribers(res.models ?? []),
          () => [],
        ),
      );
    }
    const names = await /** @type {Promise<string[]>} */ (listed.current.get(id));
    if (modeNow.current !== id) return;
    setKnown(names);
  }
  const sync = () => {
    setSynced(modeNow.current);
    void suggest();
  };
  useLayoutEffect(sync, []);
  useLayoutEffect(() => {
    if (keyMode === 'edit' && focusKey.current) fields.key.current?.focus(); // Replace
    focusKey.current = false;
  }, [keyMode]);

  // Every save, one at a time: a language picked is saved as picked, and
  // the form's other saves wait for it (their redraw shows it).
  const [queue] = useState(() =>
    saveQueue({
      failed: (err) => toast(message(err), { type: 'error' }),
      refresh: loadConfig,
      redraw: () => setLanguage(cfg().voice.language ?? OFF),
    }),
  );

  /**
   * Saves `body`; once saved, the pane is drawn anew. A failed save leaves
   * the form as typed — `revert` puts back a pick that saves itself.
   * @param {Record<string, string | null>} body @param {string} [done] a toast on success
   * @param {() => void} [revert]
   */
  const apply = (body, done = '', revert = undefined) => {
    setInert(true);
    void queue(async () => {
      try {
        await api.setVoice(body);
        await loadConfig();
      } catch (err) {
        toast(message(err), { type: 'error' });
        setInert(false);
        revert?.();
        setSending(false);
        return;
      }
      if (done) toast(done);
      redraw();
    });
  };

  const pickConnection = (/** @type {string} */ next) => {
    setMode(next);
    modeNow.current = next;
    // A custom endpoint waits for its address: Save sends it.
    if (next === CUSTOM) return sync();
    void apply(pickBody(next, fields.model.current?.value ?? model), '', () => {
      setMode(stored);
      modeNow.current = stored;
      sync();
    });
  };
  const pickLanguage = (/** @type {string} */ next) => {
    setLanguage(next);
    void queue(async () => {
      await api.setVoice({ language: next || null });
      await loadConfig();
    });
  };
  // What the fields show now, not only what `input` events said.
  const form = () => ({
    mode: modeNow.current,
    baseUrl: fields.baseUrl.current?.value ?? baseUrl,
    keyMode,
    key: fields.key.current?.value ?? key,
    model: fields.model.current?.value ?? model,
  });
  const save = () => {
    setSending(true);
    void apply(saveBody(form()), t('cfg.saved'));
  };
  const saveOff = sending || off || !voiceDirty({ mode: synced, baseUrl, keyMode, key, model }, voice, stored);

  const custom = synced === CUSTOM;
  const keyBox =
    keyMode === 'keep'
      ? html`
          <div class="lv-cfg-key-set">
            <span class="lv-cfg-key-dot"></span>
            <span class="lv-cfg-key-mask">${t('cfg.apiKeySet', { hint: voice.api_key.hint || '' })}</span>
            <${GhostButton}
              label=${t('cfg.replace')}
              disabled=${off}
              onClick=${() => {
                focusKey.current = true;
                setKeyMode('edit');
              }}
            />
            <${GhostButton}
              label=${t('cfg.clear')}
              disabled=${off}
              onClick=${() => setKeyMode('clear')}
            />
          </div>
        `
      : keyMode === 'clear'
        ? html`
            <div class="lv-cfg-key-set">
              <span class="lv-cfg-key-mask">${t('cfg.apiKeyNone')}</span>
              <${GhostButton}
                label=${t('cfg.keep')}
                onClick=${() => setKeyMode('keep')}
              />
            </div>
          `
        : html`
            <${TextInput}
              ref=${fields.key}
              type="password"
              placeholder=${t('cfg.apiKeyNone')}
              value=${key}
              onValue=${setKey}
              disabled=${off}
            />
          `;

  // A connection that leads nowhere turned voice input off without a word
  // anywhere else: say which, so it doesn't read as a lost setting.
  return html`
    <div class="lv-cfg-pane-title">${t('voice.settingsTitle')}</div>
    <${ReadOnlyNotice} config=${c} />
    ${voice.problem && html`<${Notice} text=${t(`voice.problem.${voice.problem}`, { id: voice.connection })} />`}
    <div
      class="lv-cfg-form"
      inert=${inert}
    >
      <${Field}
        label=${t('voice.connection')}
        id=${ids.where}
        hint=${sentTo(synced, baseUrl, c, t)}
      >
        <${Select}
          id=${ids.where}
          options=${connectionOptions(c, t)}
          value=${mode}
          onPick=${pickConnection}
          disabled=${off}
        />
      <//>
      <${Field}
        label=${t('voice.address')}
        id=${ids.baseUrl}
        hint=${t('voice.addressHint')}
        hidden=${!custom}
      >
        <${TextInput}
          ref=${fields.baseUrl}
          id=${ids.baseUrl}
          mono=${true}
          placeholder="https://api.openai.com/v1"
          value=${baseUrl}
          onValue=${(/** @type {string} */ v) => {
            setBaseUrl(v);
            sync();
          }}
          disabled=${off}
        />
      <//>
      <${Field}
        label=${t('cfg.apiKey')}
        hint=${t('cfg.apiKeyNote')}
        hidden=${!custom}
      >
        <div class="lv-cfg-key">${keyBox}</div>
      <//>
      <${Field}
        label=${t('voice.model')}
        id=${ids.model}
        hint=${t('voice.modelHint')}
        hidden=${synced === OFF}
        foot=${html`
          <datalist id="voice-models">
            ${known.map((name) => html`<option key=${name} value=${name}></option>`)}
          </datalist>
        `}
      >
        <${TextInput}
          ref=${fields.model}
          id=${ids.model}
          mono=${true}
          placeholder="gpt-transcribe"
          list="voice-models"
          value=${model}
          onValue=${setModel}
          disabled=${off}
        />
      <//>
      <${Field}
        label=${t('voice.language')}
        id=${ids.language}
        hint=${t('voice.languageHint')}
        hidden=${synced === OFF}
      >
        <${Select}
          id=${ids.language}
          options=${languageOptions(voice, t)}
          value=${language}
          onPick=${pickLanguage}
          disabled=${off}
        />
      <//>
    </div>
    <div
      class="lv-cfg-form-actions"
      hidden=${synced === OFF}
    >
      ${voice.enabled && html`<${Trial} />`}
      <div class="lv-cfg-form-end">
        <button
          class="lv-btn lv-btn-primary"
          type="button"
          disabled=${saveOff}
          onClick=${save}
        >
          ${t('cfg.save')}
        </button>
      </div>
    </div>
  `;
}

/**
 * "Try a sentence" (once a connection is saved): record, then transcribe
 * through POST /api/transcribe — the microphone, the key, the model and the
 * language in one go, which a look at the endpoint's model list can't vouch
 * for.
 */
function Trial() {
  const box = useRef(/** @type {HTMLDivElement | null} */ (null));
  const [button, setButton] = useState({ label: t('voice.try'), disabled: false });
  const [out, setOut] = useState({ text: t('voice.tryHint'), bad: false });
  /** @type {import('../../vendor/preact-hooks.js').Ref<import('../chat/voice/voice-recorder.js').Capture | null>} */
  const capture = useRef(null);
  const busy = useRef(false);
  const say = (/** @type {string} */ text, bad = false) => setOut({ text, bad });

  async function stop() {
    const taken = capture.current;
    if (!taken) return;
    capture.current = null;
    busy.current = true;
    setButton({ label: t('voice.try'), disabled: true });
    say(t('voice.working'));
    try {
      const { wav, peakDb } = await toWav(await taken.stop());
      if (peakDb < SILENCE_DB) {
        say(t('voice.silent'), true);
        return;
      }
      const { text } = await api.transcribe(wav);
      say(String(text ?? '').trim() || t('voice.empty'));
    } catch (err) {
      say(t('voice.failed', { reason: /** @type {any} */ (err)?.message || '' }), true);
    } finally {
      busy.current = false;
      setButton((b) => ({ ...b, disabled: false }));
    }
  }

  async function click() {
    if (busy.current) return;
    if (capture.current) return void stop();
    const blocked = captureBlocked();
    if (blocked) {
      say(t(blocked === 'insecure' ? 'voice.insecure' : 'voice.unsupported'), true);
      return;
    }
    // Taken now: the element is gone once the pane is closed or drawn anew.
    const node = box.current;
    busy.current = true;
    try {
      capture.current = await startCapture({ lost: () => void stop() });
    } catch (err) {
      const e = /** @type {any} */ (err);
      say(t('voice.micFailed', { reason: e?.message || e?.name || '' }), true);
      return;
    } finally {
      busy.current = false;
    }
    // The pane was closed while the browser asked: nothing to show it in.
    if (!node?.isConnected) {
      capture.current.discard();
      capture.current = null;
      return;
    }
    setButton((b) => ({ ...b, label: t('voice.tryStop') }));
    say(t('voice.trying'));
    // Settings closed mid-take: no microphone stays open out of sight.
    const watch = setInterval(() => {
      if (!capture.current) return clearInterval(watch);
      if (node.isConnected) return;
      capture.current.discard();
      capture.current = null;
    }, 500);
  }

  return html`
    <div
      ref=${box}
      class="lv-cfg-test-row"
    >
      <button
        class="lv-btn lv-cfg-test-btn"
        type="button"
        disabled=${button.disabled}
        onClick=${click}
      >
        ${button.label}
      </button>
      <span
        class=${cls('lv-cfg-test-result', out.bad && 'lv-bad')}
        role="status"
      >
        ${out.text}
      </span>
    </div>
  `;
}

/** The Settings → Voice input pane. @returns {{ node: HTMLElement, dispose: () => void }} */
export function buildVoicePane() {
  const node = document.createElement('div');
  node.className = 'lv-cfg-pane';
  render(html`<${VoicePane} />`, node);
  return { node, dispose: () => render(null, node) };
}

'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const KEYBOARD_JS_PATH = path.resolve(__dirname, '../js/keyboard.js');
const KEYBOARD_CODE = fs.readFileSync(KEYBOARD_JS_PATH, 'utf8');

function createKeyboardSandbox({ hasConfigReady = true, initialEnv = null, locationSearch = '' } = {}) {
  const createdClients = [];
  const obsCalls = [];
  const consoleWarns = [];
  const elements = new Map();
  let resolveConfigReady = null;
  let rejectConfigReady = null;

  function makeEl(id) {
    if (!elements.has(id)) {
      elements.set(id, {
        id,
        textContent: '',
        className: '',
        style: {},
        dataset: {},
        classList: {
          add() {},
          remove() {},
          toggle() {},
          contains() { return false; },
        },
        appendChild() {},
        addEventListener() {},
      });
    }
    return elements.get(id);
  }

  const env = initialEnv ? { ...initialEnv } : {
    OBS_DEFAULT_ADDRESS: 'ws://localhost:4455',
    OBS_DEFAULT_PASSWORD: '',
    OBS_MEDIA_SOURCES: { bgm: 'BGM', keyboardBgm: 'BGM' },
    OBS_AUDIO_SOURCES: { desktop: 'Desktop Audio' },
  };
  if (hasConfigReady) {
    env.configReady = new Promise((resolve, reject) => {
      resolveConfigReady = resolve;
      rejectConfigReady = reject;
    });
  }

  const sandbox = {
    console: { log() {}, info() {}, warn(...args) { consoleWarns.push(args.join(' ')); }, error() {} },
    Promise,
    Date,
    Array,
    Math,
    Number,
    Boolean,
    String,
    Object,
    location: { protocol: 'http:', host: 'localhost:8080', hostname: 'localhost', search: locationSearch },
    document: {
      getElementById: makeEl,
      createElement: () => makeEl(`dyn-${elements.size}`),
    },
    navigator: {},
    fetch: () => Promise.resolve({ ok: true }),
    setInterval: () => 1,
    setTimeout: () => 2,
    clearTimeout: () => {},
    addEventListener() {},
    BroadcastChannel: class {
      postMessage() {}
      close() {}
    },
    OBSWidgetsEnv: env,
    OBSWidgetsClient: {
      createManagedObsClient(opts) {
        const listeners = {};
        let connectCalls = 0;
        const fakeInstance = {
          on(ev, fn) {
            listeners[ev] = fn;
          },
          call(req, args) {
            obsCalls.push({ req, args });
            return Promise.resolve({});
          },
          reidentify() {
            return Promise.resolve({});
          },
        };
        const record = {
          opts,
          listeners,
          getConnectCalls: () => connectCalls,
          triggerConnected() {
            opts.onConnected(fakeInstance);
          },
        };
        createdClients.push(record);
        opts.setupListeners(fakeInstance);
        return {
          connect() {
            connectCalls += 1;
          },
        };
      },
    },
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;

  vm.runInNewContext(KEYBOARD_CODE, sandbox, { filename: 'KeyboardVisualizer/js/keyboard.js' });

  return {
    env,
    createdClients,
    obsCalls,
    consoleWarns,
    resolveConfigReady,
    rejectConfigReady,
    getObsConfig: () => vm.runInNewContext('OBS_CONFIG', sandbox),
  };
}

test('Issue #198: keyboard.js waits for configReady and resyncs custom OBS names/address/password before connect', async () => {
  const h = createKeyboardSandbox();
  assert.equal(h.createdClients.length, 0);

  // env-config が非同期マージする値をシミュレート
  h.env.OBS_DEFAULT_ADDRESS = 'ws://127.0.0.1:4466';
  h.env.OBS_DEFAULT_PASSWORD = 'merged-secret-password';
  h.env.OBS_MEDIA_SOURCES.bgm = 'Private用BGM';
  h.env.OBS_MEDIA_SOURCES.keyboardBgm = '鍵盤用BGM';
  h.env.OBS_AUDIO_SOURCES.desktop = 'デスクトップ音声キャプチャ';

  h.resolveConfigReady({});
  await new Promise((r) => setImmediate(r));

  assert.equal(h.createdClients.length, 1);
  assert.equal(h.createdClients[0].getConnectCalls(), 1);
  assert.deepEqual(Array.from(h.createdClients[0].opts.addresses), ['ws://127.0.0.1:4466']);
  assert.equal(h.createdClients[0].opts.password, 'merged-secret-password');

  const cfg = h.getObsConfig();
  assert.equal(cfg.address, 'ws://127.0.0.1:4466');
  assert.equal(cfg.password, 'merged-secret-password');
  assert.equal(cfg.bgmSource, '鍵盤用BGM');
  assert.equal('filterFadeIn' in cfg, false);
  assert.equal('filterFadeOut' in cfg, false);
  assert.equal(cfg.monitorAudioSource, 'デスクトップ音声キャプチャ');
});

test('Issue #202: empty keyboardBgm falls back to default BGM and never falls back to legacy bgm', async () => {
  const h = createKeyboardSandbox();
  h.env.OBS_MEDIA_SOURCES.bgm = '作業用BGM';
  h.env.OBS_MEDIA_SOURCES.keyboardBgm = '';

  h.resolveConfigReady({});
  await new Promise((r) => setImmediate(r));

  const cfg = h.getObsConfig();
  assert.equal(cfg.bgmSource, 'BGM');
});

test('Issue #198: keyboard.js falls back to defaults and still connects when configReady rejects', async () => {
  const h = createKeyboardSandbox();
  assert.equal(h.createdClients.length, 0);

  h.rejectConfigReady(new Error('config fetch failed'));
  await new Promise((r) => setImmediate(r));

  assert.equal(h.createdClients.length, 1);
  assert.equal(h.createdClients[0].getConnectCalls(), 1);
  const cfg = h.getObsConfig();
  assert.equal(cfg.bgmSource, 'BGM');
  assert.equal('filterFadeIn' in cfg, false);
  assert.equal('filterFadeOut' in cfg, false);
  assert.equal(cfg.monitorAudioSource, 'Desktop Audio');
});

test('Issue #198: keyboard.js connects immediately with defaults when configReady is absent', () => {
  const h = createKeyboardSandbox({ hasConfigReady: false });
  assert.equal(h.createdClients.length, 1);
  assert.equal(h.createdClients[0].getConnectCalls(), 1);
  const cfg = h.getObsConfig();
  assert.equal(cfg.bgmSource, 'BGM');
  assert.equal(cfg.monitorAudioSource, 'Desktop Audio');
  assert.equal(cfg.fadeOutMs, 1200);
  assert.equal(cfg.fadeInMs, 1200);
});

test('Issue #218: configReady syncs fadeOutMs / fadeInMs, falls back to 1200 on invalid values, and respects valid query overrides', async () => {
  // 1. Valid env values synced after configReady
  const hValid = createKeyboardSandbox();
  hValid.env.KEYBOARD_BGM_FADE_OUT_MS = 400;
  hValid.env.KEYBOARD_BGM_FADE_IN_MS = 2500;
  hValid.resolveConfigReady({});
  await new Promise((r) => setImmediate(r));
  assert.equal(hValid.getObsConfig().fadeOutMs, 400);
  assert.equal(hValid.getObsConfig().fadeInMs, 2500);

  // 2. Invalid env values fall back to 1200 with warning
  const hInvalid = createKeyboardSandbox();
  hInvalid.env.KEYBOARD_BGM_FADE_OUT_MS = -5;
  hInvalid.env.KEYBOARD_BGM_FADE_IN_MS = 'abc';
  hInvalid.resolveConfigReady({});
  await new Promise((r) => setImmediate(r));
  assert.equal(hInvalid.getObsConfig().fadeOutMs, 1200);
  assert.equal(hInvalid.getObsConfig().fadeInMs, 1200);
  assert.ok(hInvalid.consoleWarns.length >= 2);

  // 3. Valid query overrides take precedence; invalid query override is ignored
  const hQuery = createKeyboardSandbox({
    hasConfigReady: false,
    locationSearch: '?fade_out_ms=0&fade_in_ms=99999',
    initialEnv: {
      OBS_DEFAULT_ADDRESS: 'ws://localhost:4455',
      OBS_DEFAULT_PASSWORD: '',
      OBS_MEDIA_SOURCES: { keyboardBgm: 'BGM' },
      OBS_AUDIO_SOURCES: { desktop: 'Desktop Audio' },
      KEYBOARD_BGM_FADE_OUT_MS: 800,
      KEYBOARD_BGM_FADE_IN_MS: 1800,
    },
  });
  assert.equal(hQuery.getObsConfig().fadeOutMs, 0);
  assert.equal(hQuery.getObsConfig().fadeInMs, 1800);
  assert.ok(hQuery.consoleWarns.some((w) => w.includes('fade_in_ms')));
});

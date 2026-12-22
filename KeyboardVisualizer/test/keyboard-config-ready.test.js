'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const KEYBOARD_JS_PATH = path.resolve(__dirname, '../js/keyboard.js');
const KEYBOARD_CODE = fs.readFileSync(KEYBOARD_JS_PATH, 'utf8');

function createKeyboardSandbox({ hasConfigReady = true, initialEnv = null } = {}) {
  const createdClients = [];
  const obsCalls = [];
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
    console: { log() {}, warn() {}, error() {} },
    Promise,
    Date,
    Array,
    Math,
    Number,
    Boolean,
    String,
    Object,
    location: { protocol: 'http:', host: 'localhost:8080', hostname: 'localhost' },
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
});

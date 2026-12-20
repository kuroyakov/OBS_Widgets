'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const HUB_CLIENT_CODE = fs.readFileSync(
  path.resolve(__dirname, '..', '..', 'shared', 'obs-hub-client.js'),
  'utf8'
);
const TICKER_CODE = fs.readFileSync(
  path.resolve(__dirname, '..', 'js', 'info.js'),
  'utf8'
);

class MockEventSource {
  constructor(url) {
    this.url = url;
    this.closed = false;
    this.listeners = new Map();
    this.onopen = null;
    this.onerror = null;
    MockEventSource.instances.push(this);
  }
  addEventListener(type, fn) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(fn);
  }
  emit(type, payload) {
    const ev = { data: typeof payload === 'string' ? payload : JSON.stringify(payload) };
    for (const fn of this.listeners.get(type) || []) fn(ev);
  }
  triggerOpen() {
    if (typeof this.onopen === 'function') this.onopen();
  }
  close() {
    this.closed = true;
  }
}
MockEventSource.instances = [];

function createTickerEnv({
  search = '',
  protocol = 'http:',
  host = 'localhost:8080',
  hostname = null,
  localEnv = null,
  serverConfig = null,
  configReadyPromise = null,
  loadHubClientScript = true,
} = {}) {
  MockEventSource.instances = [];
  const warns = [];
  const resolvedHostname =
    hostname !== null
      ? hostname
      : (host ? host.replace(/:\d+$/, '') : '');
  const storage = new Map();
  const localStorage = {
    getItem: (k) => (storage.has(k) ? storage.get(k) : null),
    setItem: (k, v) => storage.set(k, String(v)),
  };

  function makeEl(id) {
    return {
      id,
      style: {},
      textContent: '',
      offsetWidth: 400,
      offsetHeight: 56,
      children: [],
      set innerHTML(v) {
        if (v === '') {
          this.children = [];
          this.textContent = '';
        }
      },
      get innerHTML() {
        return this.textContent;
      },
      appendChild(ch) {
        this.children.push(ch);
        this.textContent += ch.textContent || ch.data || '';
        return ch;
      },
      cloneNode() {
        return { removeAttribute() {}, setAttribute() {}, remove() {} };
      },
    };
  }

  const track = makeEl('ticker-track');
  const item = makeEl('ticker-item');
  const doc = {
    getElementById: (id) => (id === 'ticker-track' ? track : item),
    createTextNode: (t) => ({ data: t, textContent: t }),
    createElement: () => makeEl('span'),
    fonts: { ready: Promise.resolve() },
  };

  let directClientCount = 0;
  let directConnectedCount = 0;
  let directListeners = {};
  const savedPosts = [];

  let resolveConfigReady = null;
  let rejectConfigReady = null;
  const configReady =
    configReadyPromise ||
    new Promise((resolve, reject) => {
      resolveConfigReady = resolve;
      rejectConfigReady = reject;
    });

  const sandbox = {
    console: { log() {}, warn(...args) { warns.push(args.join(' ')); }, error() {} },
    Promise,
    URL,
    URLSearchParams,
    encodeURIComponent,
    localStorage,
    document: doc,
    location: {
      protocol,
      host,
      hostname: resolvedHostname,
      origin: protocol === 'file:' ? 'null' : `${protocol}//${host}`,
      search,
    },
    setInterval: () => 1,
    setTimeout: () => 2,
    clearTimeout: () => {},
    BroadcastChannel: class {
      constructor() {}
      close() {}
    },
    addEventListener: () => {},
    EventSource: MockEventSource,
    authFetch: async (url, opts) => {
      if (url === '/api/twitch/save-config' && opts && opts.body) {
        savedPosts.push(JSON.parse(opts.body));
      }
      return { ok: true, status: 200, json: async () => ({}) };
    },
    fetch: async () => ({ ok: true, status: 200, json: async () => ({}) }),
    OBSWidgetsEnv: {
      OBS_FALLBACK_ADDRESSES: ['ws://127.0.0.1:4455'],
      OBS_DEFAULT_PASSWORD: '',
      OBS_SCENE_NAMES: {
        starting: 'Starting',
        liveMain: 'Live Main',
        liveChat: 'Live Chat',
        ending: 'Ending',
        intermission: '',
      },
      configReady,
    },
    OBSWidgetsClient: {
      createManagedObsClient: (cfg) => {
        directClientCount += 1;
        cfg.setupListeners({
          on: (ev, fn) => {
            directListeners[ev] = fn;
          },
        });
        return {
          connect: () => {
            directConnectedCount += 1;
          },
        };
      },
    },
  };
  if (localEnv) sandbox.OBS_LOCAL_ENV = localEnv;
  if (serverConfig) sandbox.OBS_SERVER_CONFIG = serverConfig;
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;

  if (loadHubClientScript) {
    vm.runInNewContext(HUB_CLIENT_CODE, sandbox, { filename: 'shared/obs-hub-client.js' });
  }
  vm.runInNewContext(TICKER_CODE, sandbox, { filename: 'Ticker/js/info.js' });

  return {
    item,
    savedPosts,
    warns,
    resolveConfigReady,
    rejectConfigReady,
    getDirectClientCount: () => directClientCount,
    getDirectConnectedCount: () => directConnectedCount,
    getDirectListeners: () => directListeners,
  };
}

test('Issue #196: default OFF uses direct client when obs_hub_enabled is omitted or configReady fails, explicit true enables Hub', async () => {
  const hDefault = createTickerEnv();
  hDefault.resolveConfigReady({});
  await new Promise((r) => setImmediate(r));
  assert.equal(hDefault.getDirectClientCount(), 1);
  assert.equal(hDefault.getDirectConnectedCount(), 1);
  assert.equal(MockEventSource.instances.length, 0);

  const hReject = createTickerEnv();
  hReject.rejectConfigReady(new Error('network error'));
  await new Promise((r) => setImmediate(r));
  assert.equal(hReject.getDirectClientCount(), 1);
  assert.equal(hReject.getDirectConnectedCount(), 1);
  assert.equal(MockEventSource.instances.length, 0);

  const hOn = createTickerEnv();
  hOn.resolveConfigReady({ obs_hub_enabled: true });
  await new Promise((r) => setImmediate(r));
  assert.equal(hOn.getDirectClientCount(), 0);
  assert.equal(MockEventSource.instances.length, 1);

  const hOff = createTickerEnv();
  hOff.resolveConfigReady({ obs_hub_enabled: false });
  await new Promise((r) => setImmediate(r));
  assert.equal(hOff.getDirectClientCount(), 1);
  assert.equal(hOff.getDirectConnectedCount(), 1);
  assert.equal(MockEventSource.instances.length, 0);
});

test('non-boolean obs_hub_enabled string "true" stays OFF (T3)', async () => {
  const h = createTickerEnv();
  h.resolveConfigReady({ obs_hub_enabled: 'true' });
  await new Promise((r) => setImmediate(r));

  assert.equal(h.getDirectClientCount(), 1);
  assert.equal(MockEventSource.instances.length, 0);
});

test('?obs_hub=1 connects via Hub SSE, applies snapshot/scene_changed/UPDATE_TICKER and skips direct client', async () => {
  const h = createTickerEnv({ search: '?obs_hub=1' });
  assert.equal(h.getDirectClientCount(), 0);
  assert.equal(MockEventSource.instances.length, 1);
  const es = MockEventSource.instances[0];
  es.triggerOpen();

  // 初回 snapshot: configReady 解決後に表示のみ反映しサーバー保存は行わない
  es.emit('snapshot', {
    ok: true,
    state: 'connected',
    epoch: 1,
    seq: 1,
    current_program_scene: 'Starting',
    last_error: null,
  });
  h.resolveConfigReady({
    obs_hub_enabled: true,
    ticker_presets: [
      { label: '開始', msg: '開始挨拶テスト' },
      { label: '通常', msg: '通常挨拶テスト' },
      { label: '離席', msg: '離席テスト' },
      { label: '終了', msg: '終了挨拶テスト' },
    ],
  });
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));

  assert.ok(h.item.textContent.includes('開始挨拶テスト'));
  assert.equal(h.savedPosts.length, 0, 'initial snapshot must not overwrite server current_ticker');

  // シーン切替イベント -> 表示更新 + サーバー保存
  es.emit('scene_changed', { epoch: 1, seq: 2, scene_name: 'Ending' });
  assert.ok(h.item.textContent.includes('終了挨拶テスト'));
  assert.equal(h.savedPosts.length, 1);
  assert.equal(h.savedPosts[0].current_ticker, '終了挨拶テスト');

  // UPDATE_TICKER CustomEvent -> 文面・速度反映
  es.emit('custom_event', {
    epoch: 1,
    seq: 3,
    event_data: { type: 'UPDATE_TICKER', text: 'カスタム告知文', speed: 120 },
  });
  assert.ok(h.item.textContent.includes('カスタム告知文'));
});

test('ST-3: stale initial Hub snapshot awaiting configReady does not overwrite newer CustomEvent', async () => {
  const h = createTickerEnv({ search: '?obs_hub=1' });
  const es = MockEventSource.instances[0];
  es.triggerOpen();

  // snapshot は configReady 待機中
  es.emit('snapshot', {
    ok: true,
    state: 'connected',
    epoch: 1,
    seq: 1,
    current_program_scene: 'Starting',
    last_error: null,
  });

  // 待機中に新しい UPDATE_TICKER が届いた
  es.emit('custom_event', {
    epoch: 1,
    seq: 2,
    event_data: { type: 'UPDATE_TICKER', text: '優先カスタム文面' },
  });
  assert.ok(h.item.textContent.includes('優先カスタム文面'));

  // その後 configReady が解決しても古い snapshot で巻き戻らない
  h.resolveConfigReady({});
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  assert.ok(h.item.textContent.includes('優先カスタム文面'));
});

test('config obs_hub_enabled=true enables Hub, while ?obs_hub=0 forces immediate rollback to direct client', async () => {
  // 1. config obs_hub_enabled=true -> Hub SSE
  const h1 = createTickerEnv();
  h1.resolveConfigReady({ obs_hub_enabled: true });
  await new Promise((r) => setImmediate(r));
  assert.equal(h1.getDirectClientCount(), 0);
  assert.equal(MockEventSource.instances.length, 1);

  // 2. ?obs_hub=0 overrides server/local config -> immediate direct client
  const h2 = createTickerEnv({
    search: '?obs_hub=0',
    localEnv: { OBS_HUB_ENABLED: true },
    serverConfig: { obs_hub_enabled: true },
  });
  assert.equal(h2.getDirectClientCount(), 1);
  assert.equal(MockEventSource.instances.length, 0);
});

test('non-recoverable Hub fallback on file:// falls back cleanly to createManagedObsClient', () => {
  const h = createTickerEnv({ search: '?obs_hub=1', protocol: 'file:' });
  assert.equal(MockEventSource.instances.length, 0);
  assert.equal(h.getDirectClientCount(), 1);
  assert.equal(h.getDirectConnectedCount(), 1);
});

test('Phase 2a: LAN / iPad Safari uses authFetch + ReadableStream SSE and falls back on 401/403', async () => {
  const { AbortController, TextDecoder, ReadableStream, TextEncoder } = globalThis;
  const encoder = new TextEncoder();

  function createLanTickerEnv(authFetchImpl) {
    const warns = [];
    const storage = new Map();
    let directClientCount = 0;
    let directConnectedCount = 0;
    function makeEl(id) {
      return {
        id, style: {}, textContent: '', offsetWidth: 400, offsetHeight: 56, children: [],
        set innerHTML(v) { if (v === '') { this.children = []; this.textContent = ''; } },
        get innerHTML() { return this.textContent; },
        appendChild(ch) { this.children.push(ch); this.textContent += ch.textContent || ch.data || ''; return ch; },
        cloneNode() { return { removeAttribute() {}, setAttribute() {}, remove() {} }; },
      };
    }
    const track = makeEl('ticker-track');
    const item = makeEl('ticker-item');
    const sandbox = {
      console: { log() {}, warn(...args) { warns.push(args.join(' ')); }, error() {} },
      Promise, URL, URLSearchParams, encodeURIComponent,
      AbortController, TextDecoder, ReadableStream,
      localStorage: { getItem: (k) => (storage.has(k) ? storage.get(k) : null), setItem: (k, v) => storage.set(k, String(v)) },
      document: {
        getElementById: (id) => (id === 'ticker-track' ? track : item),
        createTextNode: (t) => ({ data: t, textContent: t }),
        createElement: () => makeEl('span'),
        fonts: { ready: Promise.resolve() },
      },
      location: { protocol: 'https:', host: '198.51.100.10:8443', hostname: '198.51.100.10', origin: 'https://198.51.100.10:8443', search: '' },
      setInterval: () => 1,
      setTimeout: () => 2,
      clearTimeout: () => {},
      BroadcastChannel: class { constructor() {} close() {} },
      addEventListener: () => {},
      authFetch: authFetchImpl,
      OBSWidgetsEnv: {
        OBS_FALLBACK_ADDRESSES: ['ws://198.51.100.10:4455'],
        OBS_DEFAULT_PASSWORD: '',
        OBS_SCENE_NAMES: { starting: 'Starting', liveMain: 'Live Main', ending: 'Ending' },
        configReady: Promise.resolve({ obs_hub_enabled: true }),
      },
      OBSWidgetsClient: {
        createManagedObsClient: (cfg) => {
          directClientCount += 1;
          cfg.setupListeners({ on() {} });
          return { connect: () => { directConnectedCount += 1; } };
        },
      },
    };
    sandbox.window = sandbox;
    sandbox.globalThis = sandbox;
    vm.runInNewContext(HUB_CLIENT_CODE, sandbox, { filename: 'shared/obs-hub-client.js' });
    vm.runInNewContext(TICKER_CODE, sandbox, { filename: 'Ticker/js/info.js' });
    return { item, warns, getDirectClientCount: () => directClientCount, getDirectConnectedCount: () => directConnectedCount };
  }

  // 1. 認証成功時は fetch SSE で受信し直接接続は開かない
  const sseCalls = [];
  const hOk = createLanTickerEnv(async (url, opts) => {
    sseCalls.push({ url, opts });
    let sent = false;
    return {
      ok: true,
      status: 200,
      headers: { get: () => 'text/event-stream' },
      body: new ReadableStream({
        pull(controller) {
          if (!sent) {
            sent = true;
            controller.enqueue(encoder.encode('event: custom_event\ndata: {"epoch":1,"seq":1,"event_data":{"type":"UPDATE_TICKER","text":"LAN受信OK"}}\n\n'));
          }
        },
      }),
    };
  });
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(sseCalls.length, 1);
  assert.equal(sseCalls[0].url, '/api/obs/hub/stream?events=scene_changed%2Ccustom_event');
  assert.equal(hOk.getDirectClientCount(), 0);
  assert.ok(hOk.item.textContent.includes('LAN受信OK'));

  // 2. 401 未認証時は理由を警告して直接接続へ非回復フォールバック
  const h401 = createLanTickerEnv(async () => ({ ok: false, status: 401, headers: { get: () => null } }));
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(h401.getDirectClientCount(), 1);
  assert.equal(h401.getDirectConnectedCount(), 1);
  assert.ok(h401.warns.some((w) => w.includes('unauthorized')));
});

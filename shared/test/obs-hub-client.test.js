'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const CLIENT_CODE = fs.readFileSync(
  path.resolve(__dirname, '..', 'obs-hub-client.js'),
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
    const list = this.listeners.get(type) || [];
    for (const fn of list) fn(ev);
  }
  triggerOpen() {
    if (typeof this.onopen === 'function') this.onopen();
  }
  triggerError() {
    if (typeof this.onerror === 'function') this.onerror(new Error('sse error'));
  }
  close() {
    this.closed = true;
  }
}
MockEventSource.instances = [];

function loadHubClient({ protocol = 'http:', host = 'localhost:8080', hostname = null, env = {} } = {}) {
  MockEventSource.instances = [];
  const timers = [];
  let nextTimerId = 1;
  const resolvedHostname =
    hostname !== null
      ? hostname
      : (host ? host.replace(/:\d+$/, '') : '');
  const sandbox = {
    console,
    Promise,
    URL,
    URLSearchParams,
    encodeURIComponent,
    location: { protocol, host, hostname: resolvedHostname, origin: `${protocol}//${host}`, search: '' },
    OBSWidgetsEnv: env,
    OBS_LOCAL_ENV: {},
    EventSource: MockEventSource,
    setTimeout: (fn, ms) => {
      const id = nextTimerId++;
      timers.push({ id, fn, ms, cleared: false });
      return id;
    },
    clearTimeout: (id) => {
      const item = timers.find((t) => t.id === id);
      if (item) item.cleared = true;
    },
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  vm.runInNewContext(CLIENT_CODE, sandbox, { filename: 'shared/obs-hub-client.js' });
  return {
    createObsHubClient: sandbox.OBSWidgetsHubClient.createObsHubClient,
    timers,
    flushNextTimer() {
      const idx = timers.findIndex((t) => !t.cleared);
      assert.notEqual(idx, -1, 'expected a pending timer');
      const [item] = timers.splice(idx, 1);
      item.fn();
      return item.ms;
    },
  };
}

test('SSE snapshot, scene_changed, custom_event and epoch/seq filtering', () => {
  const { createObsHubClient } = loadHubClient();
  const scenes = [];
  const customs = [];
  const snapshots = [];

  const client = createObsHubClient({
    events: ['scene_changed', 'custom_event'],
    onSnapshot: (s) => snapshots.push(s),
    onSceneChanged: (d) => scenes.push(d),
    onCustomEvent: (d) => customs.push(d),
  });
  client.connect();

  assert.equal(MockEventSource.instances.length, 1);
  const es = MockEventSource.instances[0];
  assert.equal(es.url, '/api/obs/hub/stream?events=scene_changed%2Ccustom_event');
  es.triggerOpen();

  es.emit('snapshot', {
    ok: true,
    state: 'connected',
    epoch: 2,
    seq: 10,
    current_program_scene: 'Starting',
    scenes: ['Starting', 'Live Main'],
    last_error: null,
  });
  assert.equal(snapshots.length, 1);
  assert.equal(client.connected, true);
  assert.equal(client.serverEpoch, 2);
  assert.equal(client.serverSeq, 10);

  // 古い epoch (1 < 2) や重複 seq (10 <= 10) は無視される
  es.emit('scene_changed', { epoch: 1, seq: 99, scene_name: 'OldScene' });
  es.emit('scene_changed', { epoch: 2, seq: 10, scene_name: 'DupScene' });
  assert.equal(scenes.length, 0);

  // 新しい seq (11) と CustomEvent (12) は受理される
  es.emit('scene_changed', { epoch: 2, seq: 11, scene_name: 'Live Main' });
  es.emit('custom_event', { epoch: 2, seq: 12, event_data: { type: 'UPDATE_TICKER', text: 'Hello' } });
  assert.equal(scenes.length, 1);
  assert.equal(scenes[0].scene_name, 'Live Main');
  assert.equal(customs.length, 1);
  assert.equal(customs[0].text, 'Hello');

  client.disconnect();
  assert.equal(es.closed, true);
});

test('ST-1: initial failure then auto-reconnect and server restart epoch re-anchor clears error & loading', () => {
  const { createObsHubClient, flushNextTimer } = loadHubClient();
  const fallbacks = [];
  const client = createObsHubClient({
    reconnectBaseMs: 100,
    reconnectMaxMs: 400,
    fallbackThreshold: 2,
    onFallback: (info) => fallbacks.push(info),
  });
  client.connect();

  // 1回目失敗 -> バックオフ 100ms
  const es1 = MockEventSource.instances[0];
  es1.triggerError();
  assert.equal(es1.closed, true);
  assert.equal(client.getUiState().hubConnected, false);
  assert.equal(client.getUiState().loading, false);
  assert.equal(client.getUiState().lastError.category, 'sse_disconnected');
  assert.equal(fallbacks.length, 0);
  assert.equal(flushNextTimer(), 100);

  // 2回目失敗 -> fallbackThreshold(2) 到達でフォールバック通知、バックオフ 200ms
  const es2 = MockEventSource.instances[1];
  es2.triggerError();
  assert.equal(fallbacks.length, 1);
  assert.equal(fallbacks[0].reason, 'sse_unreachable');
  assert.equal(fallbacks[0].recoverable, true);
  assert.equal(flushNextTimer(), 200);

  // 3回目で復帰 (初期接続成功 + snapshot) -> lastError/loading/fallbackNotified すべてクリア (ST-1)
  const es3 = MockEventSource.instances[2];
  es3.triggerOpen();
  es3.emit('snapshot', {
    ok: true,
    state: 'connected',
    epoch: 5,
    seq: 20,
    current_program_scene: 'Live Main',
    last_error: null,
  });
  const uiReady = client.getUiState();
  assert.equal(uiReady.hubConnected, true);
  assert.equal(uiReady.controlsDisabled, false);
  assert.equal(uiReady.loading, false);
  assert.equal(uiReady.initialized, true);
  assert.equal(uiReady.lastError, null);

  // サーバー再起動で epoch が 5 -> 1 へ戻っても、SSE 再接続後の初回 snapshot で安全に再アンカーする
  es3.triggerError();
  flushNextTimer();
  const es4 = MockEventSource.instances[3];
  es4.triggerOpen();
  es4.emit('snapshot', {
    ok: true,
    state: 'connected',
    epoch: 1,
    seq: 2,
    current_program_scene: 'Starting',
    last_error: null,
  });
  assert.equal(client.serverEpoch, 1);
  assert.equal(client.serverSeq, 2);
  assert.equal(client.getUiState().hubConnected, true);
  assert.equal(client.getUiState().lastError, null);
});

test('ST-2: config_corrupt state transitions cleanly back to connected after repair', () => {
  const { createObsHubClient } = loadHubClient();
  const states = [];
  const client = createObsHubClient({
    onStateChange: (st) => states.push(st),
  });
  client.connect();

  const es = MockEventSource.instances[0];
  es.triggerOpen();
  es.emit('snapshot', {
    ok: true,
    state: 'config_corrupt',
    epoch: 1,
    seq: 1,
    last_error: { category: 'config_corrupt', retryable: false, message: 'corrupt' },
  });
  assert.equal(client.getUiState().hubState, 'config_corrupt');
  assert.equal(client.getUiState().controlsDisabled, true);
  assert.equal(client.getUiState().lastError.category, 'config_corrupt');

  // 修復・復帰
  es.emit('snapshot', {
    ok: true,
    state: 'connected',
    epoch: 2,
    seq: 3,
    current_program_scene: 'Live Main',
    last_error: null,
  });
  assert.equal(client.getUiState().hubState, 'connected');
  assert.equal(client.getUiState().hubConnected, true);
  assert.equal(client.getUiState().controlsDisabled, false);
  assert.equal(client.getUiState().lastError, null);
  assert.deepEqual(states, ['config_corrupt', 'connected']);
});

test('ST-3: pre-await epoch discards stale fetchState and separates hubConnected from inFlightCount', async () => {
  const resolvers = [];
  const fetchImpl = () => new Promise((resolve) => resolvers.push(resolve));
  const { createObsHubClient } = loadHubClient();
  const snapshots = [];

  const client = createObsHubClient({
    fetchImpl,
    onSnapshot: (s) => snapshots.push(s),
  });
  client.connect();
  const es = MockEventSource.instances[0];
  es.triggerOpen();
  es.emit('snapshot', { ok: true, state: 'connected', epoch: 2, seq: 5, current_program_scene: 'Live Main', last_error: null });

  // 2 本の fetchState を並行起動し、古い1本目が遅れて返っても破棄されること (ST-3)
  const p1 = client.fetchState();
  const p2 = client.fetchState();
  resolvers[1]({
    ok: true,
    status: 200,
    json: async () => ({ ok: true, state: 'connected', epoch: 2, seq: 8, current_program_scene: 'NewScene', last_error: null }),
  });
  await p2;
  assert.equal(client.snapshot.current_program_scene, 'NewScene');

  resolvers[0]({
    ok: true,
    status: 200,
    json: async () => ({ ok: true, state: 'connected', epoch: 2, seq: 9, current_program_scene: 'StaleFromP1', last_error: null }),
  });
  const staleRes = await p1;
  assert.equal(staleRes, null);
  assert.equal(client.snapshot.current_program_scene, 'NewScene');

  // UI 無効化カウンタ分離: runOperation 中に例外が起きても inFlightCount が 0 へ戻り固着しない
  const done1 = client.beginOperation();
  assert.equal(client.getUiState().hubConnected, true);
  assert.equal(client.getUiState().inFlightCount, 1);
  assert.equal(client.getUiState().controlsDisabled, true);

  await assert.rejects(
    client.runOperation(async () => {
      assert.equal(client.getUiState().inFlightCount, 2);
      throw new Error('command failed');
    }),
    /command failed/
  );
  assert.equal(client.getUiState().inFlightCount, 1);
  // 冪等リリース (2 回呼んでも 0 未満にならない)
  done1();
  done1();
  assert.equal(client.getUiState().inFlightCount, 0);
  assert.equal(client.getUiState().controlsDisabled, false);
});

test('file:// origin emits non-recoverable fallback without opening EventSource', () => {
  const { createObsHubClient } = loadHubClient({ protocol: 'file:', host: '' });
  const fallbacks = [];
  const client = createObsHubClient({
    onFallback: (info) => fallbacks.push(info),
  });
  client.connect();

  assert.equal(MockEventSource.instances.length, 0);
  assert.equal(fallbacks.length, 1);
  assert.equal(fallbacks[0].reason, 'file_origin');
  assert.equal(fallbacks[0].recoverable, false);
});

test('Phase 1 Plan B: non-localhost (LAN / iPad Safari) emits non-recoverable fallback with explicit reason and no reconnect loop', () => {
  const { createObsHubClient, timers } = loadHubClient({
    protocol: 'https:',
    host: '198.51.100.10:8443',
    hostname: '198.51.100.10',
  });
  const errors = [];
  const fallbacks = [];
  const client = createObsHubClient({
    onError: (err) => errors.push(err),
    onFallback: (info) => fallbacks.push(info),
  });
  client.connect();

  // EventSource を開かず、無限再接続タイマーも積まない
  assert.equal(MockEventSource.instances.length, 0);
  assert.equal(timers.length, 0);
  assert.equal(errors.length, 1);
  assert.equal(errors[0].category, 'non_localhost_unsupported');
  assert.equal(errors[0].retryable, false);
  assert.match(errors[0].message, /localhost/);
  assert.match(errors[0].message, /Phase 2a\/2c/);
  assert.equal(fallbacks.length, 1);
  assert.equal(fallbacks[0].reason, 'non_localhost_unsupported');
  assert.equal(fallbacks[0].recoverable, false);
  assert.equal(fallbacks[0].message, errors[0].message);
  assert.equal(client.getUiState().lastError.category, 'non_localhost_unsupported');
});

test('Phase 1 Plan B: loopback hosts (127.0.0.1 / [::1]) are allowed while non-localhost apiBase is rejected', () => {
  const h127 = loadHubClient({ protocol: 'http:', host: '127.0.0.1:8080', hostname: '127.0.0.1' });
  const c127 = h127.createObsHubClient();
  c127.connect();
  assert.equal(MockEventSource.instances.length, 1);

  const hv6 = loadHubClient({ protocol: 'http:', host: '[::1]:8080', hostname: '::1' });
  const cv6 = hv6.createObsHubClient();
  cv6.connect();
  assert.equal(MockEventSource.instances.length, 1);

  // localhost ページから非 localhost の apiBase へ SSE を張ろうとした場合も対象外として明示拒否
  const hRemoteBase = loadHubClient({ protocol: 'http:', host: 'localhost:8080', hostname: 'localhost' });
  const fallbacks = [];
  const cRemoteBase = hRemoteBase.createObsHubClient({
    apiBase: 'https://203.0.113.25:8443',
    onFallback: (info) => fallbacks.push(info),
  });
  cRemoteBase.connect();
  assert.equal(MockEventSource.instances.length, 0);
  assert.equal(fallbacks.length, 1);
  assert.equal(fallbacks[0].reason, 'non_localhost_unsupported');
  assert.equal(fallbacks[0].recoverable, false);
});

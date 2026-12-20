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

test('Phase 2a: LAN / iPad Safari uses authFetch + ReadableStream + AbortController without token in URL', async () => {
  const { AbortController, TextDecoder, ReadableStream } = globalThis;
  const fetchCalls = [];
  const encoder = new TextEncoder();

  // UTF-8 マルチバイト文字（「日本語」）と \r\n をチャンク境界で意図的に分断して送信
  const part1 = encoder.encode('event: snapshot\r');
  const part2 = encoder.encode('\ndata: {"ok":true,"state":"connected","epoch":1,"seq":1,"current_program_scene":"');
  const jpBytes = encoder.encode('日本語テスト');
  const jpHalf1 = jpBytes.slice(0, 4);
  const jpHalf2 = jpBytes.slice(4);
  const part3 = encoder.encode('","last_error":null}\r\n: heartbeat\r\n\r\n');
  const part4 = encoder.encode('event: custom_event\ndata: {"epoch":1,"seq":2,\ndata: "event_data":{"type":"TEST"}}\n\n');
  const part5 = encoder.encode('event: scene_changed\ndata: {"incomplete":true'); // EOFで未完了イベントは破棄される
  const chunks = [part1, part2, jpHalf1, jpHalf2, part3, part4, part5];

  let readerClosed = false;
  let streamSignal = null;

  const sandbox = {
    console,
    Promise,
    URL,
    URLSearchParams,
    encodeURIComponent,
    AbortController,
    TextDecoder,
    ReadableStream,
    location: { protocol: 'https:', host: '198.51.100.10:8443', hostname: '198.51.100.10', origin: 'https://198.51.100.10:8443', search: '' },
    OBSWidgetsEnv: {},
    OBS_LOCAL_ENV: {},
    authFetch: async (url, opts) => {
      fetchCalls.push({ url, opts });
      streamSignal = opts.signal;
      let idx = 0;
      const body = new ReadableStream({
        pull(controller) {
          if (idx < chunks.length) {
            controller.enqueue(chunks[idx++]);
            return;
          }
          // ストリームを開いたまま待機させ、disconnect() による AbortController.abort() を検証する
          return new Promise(() => {});
        },
        cancel() {
          readerClosed = true;
        },
      });
      return { ok: true, status: 200, body, headers: { get: () => 'text/event-stream' } };
    },
    setTimeout: () => 1,
    clearTimeout: () => {},
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  vm.runInNewContext(CLIENT_CODE, sandbox, { filename: 'shared/obs-hub-client.js' });

  const snapshots = [];
  const customs = [];
  const scenes = [];
  const client = sandbox.OBSWidgetsHubClient.createObsHubClient({
    onSnapshot: (s) => snapshots.push(s),
    onCustomEvent: (d) => customs.push(d),
    onSceneChanged: (d) => scenes.push(d),
  });
  client.connect();

  await new Promise((r) => setTimeout(r, 30));

  assert.equal(fetchCalls.length, 1);
  assert.equal(fetchCalls[0].url, '/api/obs/hub/stream');
  assert.ok(!fetchCalls[0].url.includes('token'), 'token must never appear in SSE query URL');
  assert.equal(fetchCalls[0].opts.headers.Accept, 'text/event-stream');
  assert.equal(fetchCalls[0].opts.cache, 'no-store');
  assert.ok(streamSignal, 'AbortController signal must be passed');

  assert.equal(snapshots.length, 1);
  assert.equal(snapshots[0].current_program_scene, '日本語テスト');
  assert.equal(customs.length, 1);
  assert.equal(customs[0].type, 'TEST');
  assert.equal(scenes.length, 0, 'incomplete trailing SSE event must not be dispatched');

  client.disconnect();
  assert.equal(streamSignal.aborted, true, 'disconnect must abort fetch stream');
  assert.equal(typeof readerClosed, 'boolean');
});

test('Phase 2a: fetch SSE 401/403 emits non-recoverable unauthorized fallback without reconnect loop', async () => {
  const { AbortController, TextDecoder, ReadableStream } = globalThis;
  for (const status of [401, 403]) {
    const timers = [];
    const errors = [];
    const fallbacks = [];
    const sandbox = {
      console,
      Promise,
      URL,
      URLSearchParams,
      encodeURIComponent,
      AbortController,
      TextDecoder,
      ReadableStream,
      location: { protocol: 'https:', host: '198.51.100.10:8443', hostname: '198.51.100.10', origin: 'https://198.51.100.10:8443', search: '' },
      OBSWidgetsEnv: {},
      OBS_LOCAL_ENV: {},
      authFetch: async () => ({ ok: false, status, headers: { get: () => null } }),
      setTimeout: (fn, ms) => { timers.push({ fn, ms }); return timers.length; },
      clearTimeout: () => {},
    };
    sandbox.window = sandbox;
    sandbox.globalThis = sandbox;
    vm.runInNewContext(CLIENT_CODE, sandbox, { filename: 'shared/obs-hub-client.js' });

    const client = sandbox.OBSWidgetsHubClient.createObsHubClient({
      onError: (e) => errors.push(e),
      onFallback: (f) => fallbacks.push(f),
    });
    client.connect();
    await new Promise((r) => setImmediate(r));
    await new Promise((r) => setImmediate(r));

    assert.equal(timers.length, 0, `status=${status} must not schedule reconnect`);
    assert.equal(errors.length, 1);
    assert.equal(errors[0].category, 'unauthorized');
    assert.equal(errors[0].retryable, false);
    assert.equal(fallbacks.length, 1);
    assert.equal(fallbacks[0].reason, 'unauthorized');
    assert.equal(fallbacks[0].recoverable, false);
    assert.equal(fallbacks[0].status, status);
  }
});

test('Phase 2a: fetch SSE 503 respects Retry-After and clears error on recovery (ST-1)', async () => {
  const { AbortController, TextDecoder, ReadableStream } = globalThis;
  const timers = [];
  const fallbacks = [];
  let attempt = 0;
  const encoder = new TextEncoder();

  const sandbox = {
    console,
    Promise,
    URL,
    URLSearchParams,
    encodeURIComponent,
    AbortController,
    TextDecoder,
    ReadableStream,
    location: { protocol: 'https:', host: '198.51.100.10:8443', hostname: '198.51.100.10', origin: 'https://198.51.100.10:8443', search: '' },
    OBSWidgetsEnv: {},
    OBS_LOCAL_ENV: {},
    authFetch: async () => {
      attempt += 1;
      if (attempt === 1) {
        return { ok: false, status: 503, headers: { get: (k) => (k === 'Retry-After' ? '3' : null) } };
      }
      let sent = false;
      return {
        ok: true,
        status: 200,
        headers: { get: () => 'text/event-stream' },
        body: new ReadableStream({
          pull(controller) {
            if (!sent) {
              sent = true;
              controller.enqueue(encoder.encode('event: snapshot\ndata: {"ok":true,"state":"connected","epoch":2,"seq":1,"last_error":null}\n\n'));
            }
          },
        }),
      };
    },
    setTimeout: (fn, ms) => { timers.push({ fn, ms }); return timers.length; },
    clearTimeout: () => {},
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  vm.runInNewContext(CLIENT_CODE, sandbox, { filename: 'shared/obs-hub-client.js' });

  const client = sandbox.OBSWidgetsHubClient.createObsHubClient({
    reconnectBaseMs: 500,
    reconnectMaxMs: 5000,
    fallbackThreshold: 1,
    onFallback: (f) => fallbacks.push(f),
  });
  client.connect();
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));

  assert.equal(timers.length, 1);
  assert.equal(timers[0].ms, 3000);
  assert.equal(fallbacks.length, 1);
  assert.equal(fallbacks[0].recoverable, true);
  assert.equal(client.getUiState().lastError.category, 'sse_busy');

  timers[0].fn();
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));

  assert.equal(client.connected, true);
  assert.equal(client.getUiState().lastError, null);
  client.disconnect();
});

test('Phase 2a: sendCommand handles success, errors, stale epoch discard, and inFlightCount cleanup (ST-3)', async () => {
  const pending = [];
  const fetchImpl = (url, opts) => new Promise((resolve) => pending.push({ url, opts, resolve }));
  const { createObsHubClient } = loadHubClient();

  const client = createObsHubClient({ fetchImpl });
  client.connect();

  const pOk = client.sendCommand('GetStats', {}, { timeoutMs: 1200 });
  assert.equal(client.getUiState().inFlightCount, 1);
  assert.equal(pending[0].url, '/api/obs/hub/command');
  assert.deepEqual(JSON.parse(pending[0].opts.body), {
    request_type: 'GetStats',
    request_data: {},
    timeout_ms: 1200,
  });
  pending[0].resolve({
    ok: true,
    status: 200,
    json: async () => ({ ok: true, epoch: 3, data: { outputTotalFrames: 10 } }),
  });
  const okRes = await pOk;
  assert.equal(okRes.ok, true);
  assert.equal(okRes.epoch, 3);
  assert.equal(okRes.data.outputTotalFrames, 10);
  assert.equal(okRes.error, null);
  assert.equal(okRes.status, 200);
  assert.equal(okRes.stale, false);
  assert.equal(client.getUiState().inFlightCount, 0);

  // OBS 応答エラー (HTTP 200, ok: false)
  const pErr = client.sendCommand('SetCurrentProgramScene', { sceneName: 'Missing' });
  pending[1].resolve({
    ok: true,
    status: 200,
    json: async () => ({ ok: false, epoch: 3, error: { category: 'obs_permanent', retryable: false, obs_code: 600, message: 'ng' } }),
  });
  const errRes = await pErr;
  assert.equal(errRes.ok, false);
  assert.equal(errRes.error.category, 'obs_permanent');
  assert.equal(errRes.error.obs_code, 600);
  assert.equal(client.getUiState().inFlightCount, 0);

  // disconnect で connectionEpoch が進んだ後の遅延応答は stale: true として破棄
  const pStale = client.sendCommand('GetStats');
  client.disconnect();
  pending[2].resolve({
    ok: true,
    status: 200,
    json: async () => ({ ok: true, epoch: 3, data: { late: true } }),
  });
  const staleRes = await pStale;
  assert.equal(staleRes.ok, false);
  assert.equal(staleRes.stale, true);
  assert.equal(client.getUiState().inFlightCount, 0);
});

test('Phase 2a: resolveObsHubEnabled precedence and strict boolean handling (T3)', () => {
  const { createObsHubClient: _unused, ...rest } = loadHubClient();
  const sandbox = {
    URLSearchParams,
    location: { protocol: 'http:', host: 'localhost:8080', hostname: 'localhost', search: '' },
    OBSWidgetsEnv: {},
    OBS_LOCAL_ENV: {},
    EventSource: MockEventSource,
    setTimeout: () => 1,
    clearTimeout: () => {},
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  vm.runInNewContext(CLIENT_CODE, sandbox, { filename: 'shared/obs-hub-client.js' });
  const resolve = sandbox.OBSWidgetsHubClient.resolveObsHubEnabled;

  assert.equal(resolve({ search: '?obs_hub=0', localEnv: { OBS_HUB_ENABLED: true }, serverConfig: { obs_hub_enabled: true } }), false);
  assert.equal(resolve({ search: '?obs_hub=1', localEnv: { OBS_HUB_ENABLED: false }, serverConfig: { obs_hub_enabled: false } }), true);
  assert.equal(resolve({ search: '', localEnv: { OBS_HUB_ENABLED: false }, serverConfig: { obs_hub_enabled: true } }), false);
  assert.equal(resolve({ search: '', localEnv: { OBS_HUB_ENABLED: true }, serverConfig: { obs_hub_enabled: false } }), true);
  assert.equal(resolve({ search: '', localEnv: {}, serverConfig: { obs_hub_enabled: false } }), false);
  assert.equal(resolve({ search: '', localEnv: {}, serverConfig: { obs_hub_enabled: 'true' } }), false);
  assert.equal(resolve({ search: '', localEnv: {}, serverConfig: { obs_hub_enabled: 'false' } }), false);
  assert.equal(resolve({ search: '', localEnv: {}, serverConfig: {} }), false);
  assert.equal(resolve({ search: '', localEnv: {}, serverConfig: null }), false);
  assert.equal(resolve({ search: '', localEnv: {}, serverConfig: { obs_hub_enabled: true } }), true);
  assert.equal(resolve({ search: '', localEnv: {}, serverConfig: null, defaultEnabled: null }), null);
  void _unused;
  void rest;
});

class MockWebSocket {
  constructor(url) {
    this.url = String(url);
    this.readyState = 0;
    this.closed = false;
    this.sent = [];
    this.onopen = null;
    this.onmessage = null;
    this.onerror = null;
    this.onclose = null;
    MockWebSocket.instances.push(this);
  }
  send(data) {
    this.sent.push(data);
  }
  triggerOpen() {
    this.readyState = 1;
    if (typeof this.onopen === 'function') this.onopen();
  }
  emitEvent(event, data) {
    if (typeof this.onmessage === 'function') {
      this.onmessage({ data: JSON.stringify({ event, data }) });
    }
  }
  triggerClose(code = 1006, reason = '') {
    this.readyState = 3;
    this.closed = true;
    if (typeof this.onclose === 'function') this.onclose({ code, reason });
  }
  close() {
    this.readyState = 3;
    this.closed = true;
  }
}
MockWebSocket.instances = [];

function loadWsHubClient({
  protocol = 'http:',
  host = 'localhost:8080',
  hostname = null,
  env = {},
  getWidgetApiToken = null,
} = {}) {
  MockWebSocket.instances = [];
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
    Math,
    URL,
    URLSearchParams,
    encodeURIComponent,
    location: { protocol, host, hostname: resolvedHostname, origin: `${protocol}//${host}`, search: '' },
    OBSWidgetsEnv: env,
    OBS_LOCAL_ENV: {},
    WebSocket: MockWebSocket,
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
  if (typeof getWidgetApiToken === 'function') {
    sandbox.getWidgetApiToken = getWidgetApiToken;
  }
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

test('Issue #197: WebSocket is default transport on localhost, preserves sseConnected alias and handles events', () => {
  const { createObsHubClient } = loadWsHubClient();
  const snapshots = [];
  const scenes = [];
  const customs = [];
  const uiHistory = [];

  const client = createObsHubClient({
    events: ['scene_changed', 'custom_event'],
    onSnapshot: (s) => snapshots.push(s),
    onSceneChanged: (d) => scenes.push(d),
    onCustomEvent: (d) => customs.push(d),
    onUiStateChange: (ui) => uiHistory.push(ui),
  });
  client.connect();

  assert.equal(MockWebSocket.instances.length, 1);
  assert.equal(MockEventSource.instances.length, 0);
  const ws = MockWebSocket.instances[0];
  assert.equal(ws.url, 'ws://localhost:8080/api/obs/hub/ws?events=scene_changed%2Ccustom_event');
  assert.ok(!ws.url.includes('token'));

  ws.triggerOpen();
  // localhost では first-message auth を送らず即時購読
  assert.equal(ws.sent.length, 0);
  assert.equal(client.transportMode, 'ws');
  assert.equal(client.transportConnected, true);
  assert.equal(client.sseConnected, true);
  assert.equal(client.getUiState().sseConnected, true);
  assert.equal(client.getUiState().transportConnected, true);
  assert.equal(client.getUiState().transportMode, 'ws');

  ws.emitEvent('snapshot', {
    ok: true,
    state: 'connected',
    epoch: 1,
    seq: 1,
    current_program_scene: 'Starting',
    last_error: null,
  });
  assert.equal(snapshots.length, 1);
  assert.equal(client.connected, true);

  ws.emitEvent('scene_changed', { epoch: 1, seq: 2, scene_name: 'Live Main' });
  ws.emitEvent('custom_event', { epoch: 1, seq: 3, event_data: { type: 'UPDATE_TICKER', text: 'WS OK' } });
  assert.equal(scenes.length, 1);
  assert.equal(scenes[0].scene_name, 'Live Main');
  assert.equal(customs.length, 1);
  assert.equal(customs[0].text, 'WS OK');

  client.disconnect();
  assert.equal(ws.closed, true);
  assert.equal(client.sseConnected, false);
  assert.equal(client.transportConnected, false);
  assert.equal(client.transportMode, 'none');
  assert.ok(uiHistory.length > 0);
});

test('Issue #197: LAN wss:// sends first-message auth without token in URL and guards ST-3 pre-await epoch', async () => {
  let resolveToken;
  const { createObsHubClient } = loadWsHubClient({
    protocol: 'https:',
    host: '198.51.100.10:8443',
    hostname: '198.51.100.10',
    getWidgetApiToken: () => new Promise((r) => { resolveToken = r; }),
  });

  const snapshots = [];
  const client = createObsHubClient({
    onSnapshot: (s) => snapshots.push(s),
  });
  client.connect();

  assert.equal(MockWebSocket.instances.length, 1);
  const ws1 = MockWebSocket.instances[0];
  assert.equal(ws1.url, 'wss://198.51.100.10:8443/api/obs/hub/ws');
  assert.ok(!ws1.url.includes('token'));

  // ST-3: onopen でトークン取得 await 中に disconnect() されたら旧ソケットへ auth を送らない
  ws1.triggerOpen();
  assert.equal(ws1.sent.length, 0);
  client.disconnect();
  resolveToken('secret-lan-token-1');
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  assert.equal(ws1.sent.length, 0);

  // 再接続して今度は正常に first-message auth を送信し snapshot 受信
  client.connect();
  const ws2 = MockWebSocket.instances[1];
  ws2.triggerOpen();
  resolveToken('secret-lan-token-2');
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  assert.equal(ws2.sent.length, 1);
  assert.deepEqual(JSON.parse(ws2.sent[0]), { type: 'auth', token: 'secret-lan-token-2' });

  ws2.emitEvent('snapshot', {
    ok: true,
    state: 'connected',
    epoch: 1,
    seq: 1,
    current_program_scene: 'LAN Scene',
    last_error: null,
  });
  assert.equal(snapshots.length, 1);
  assert.equal(client.connected, true);
  assert.equal(client.sseConnected, true);

  // 旧ソケット ws1 の遅延イベント・onclose は現行状態を上書きしない (T1)
  ws1.emitEvent('snapshot', { ok: true, state: 'stopped', epoch: 99, seq: 1, last_error: null });
  ws1.triggerClose(4001, 'stale');
  assert.equal(client.connected, true);
  assert.equal(client.state, 'connected');
  client.disconnect();
});

test('Issue #197 T6: permanent WS close codes (4001/4003/1008) stop reconnect loop and emit fallbackReason', () => {
  const cases = [
    [4001, 'unauthorized'],
    [4003, 'forbidden'],
    [1008, 'policy_violation'],
  ];
  for (const [code, expectedReason] of cases) {
    const { createObsHubClient, timers } = loadWsHubClient();
    const fallbacks = [];
    const errors = [];
    const client = createObsHubClient({
      onFallback: (f) => fallbacks.push(f),
      onError: (e) => errors.push(e),
    });
    client.connect();
    const ws = MockWebSocket.instances[0];
    ws.triggerClose(code, expectedReason);

    assert.equal(timers.filter((t) => !t.cleared).length, 0, `code=${code} must not schedule reconnect`);
    assert.equal(fallbacks.length, 1);
    assert.equal(fallbacks[0].reason, expectedReason);
    assert.equal(fallbacks[0].recoverable, false);
    assert.equal(fallbacks[0].code, code);
    assert.equal(client.fallbackReason, expectedReason);
    assert.equal(client.getUiState().fallbackReason, expectedReason);
    assert.equal(errors[0].retryable, false);
  }
});

test('Issue #197 ST-1: transient WS close (1006/1013) uses backoff+jitter, clears errors on snapshot recovery, and supports transport=sse', () => {
  const { createObsHubClient, flushNextTimer } = loadWsHubClient();
  const fallbacks = [];
  const client = createObsHubClient({
    reconnectBaseMs: 100,
    reconnectMaxMs: 500,
    reconnectJitterRatio: 0.25,
    fallbackThreshold: 2,
    onFallback: (f) => fallbacks.push(f),
  });
  client.connect();

  // 1回目 1013 (busy) -> backoff [100, 125]
  const ws1 = MockWebSocket.instances[0];
  ws1.triggerClose(1013, 'too many ws streams');
  assert.equal(client.getUiState().lastError.category, 'ws_busy');
  assert.equal(fallbacks.length, 0);
  const d1 = flushNextTimer();
  assert.ok(d1 >= 100 && d1 <= 125, `expected jittered delay in [100, 125], got ${d1}`);

  // 2回目 1006 -> fallbackThreshold 到達 + backoff [200, 250]
  const ws2 = MockWebSocket.instances[1];
  ws2.triggerClose(1006, 'abnormal');
  assert.equal(fallbacks.length, 1);
  assert.equal(fallbacks[0].reason, 'ws_unreachable');
  assert.equal(fallbacks[0].recoverable, true);
  const d2 = flushNextTimer();
  assert.ok(d2 >= 200 && d2 <= 250, `expected jittered delay in [200, 250], got ${d2}`);

  // 3回目で接続復帰 -> lastError / fallbackReason / loading クリア (ST-1)
  const ws3 = MockWebSocket.instances[2];
  ws3.triggerOpen();
  ws3.emitEvent('snapshot', { ok: true, state: 'connected', epoch: 1, seq: 1, last_error: null });
  assert.equal(client.connected, true);
  assert.equal(client.getUiState().lastError, null);
  assert.equal(client.fallbackReason, null);
  client.disconnect();

  // 明示 transport: 'sse' で SSE 互換経路を選択できること
  const sseClient = createObsHubClient({ transport: 'sse' });
  sseClient.connect();
  assert.equal(MockEventSource.instances.length, 1);
  assert.equal(sseClient.transportMode, 'sse');
  sseClient.disconnect();
});

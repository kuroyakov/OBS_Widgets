'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const REPO_ROOT = path.resolve(__dirname, '..', '..');
const HUB_CLIENT_CODE = fs.readFileSync(path.join(REPO_ROOT, 'shared', 'obs-hub-client.js'), 'utf8');
const CHATCANVAS_OVERLAY_CODE = fs.readFileSync(path.join(REPO_ROOT, 'ChatCanvas', 'js', 'overlay.js'), 'utf8');
const WEBCANVAS_OVERLAY_CODE = fs.readFileSync(path.join(REPO_ROOT, 'WebCanvas', 'js', 'overlay.js'), 'utf8');
const KEYBOARD_VIEWER_CODE = fs.readFileSync(path.join(REPO_ROOT, 'KeyboardVisualizer', 'js', 'viewer.js'), 'utf8');
const ADMIN_CODE = fs.readFileSync(path.join(REPO_ROOT, 'Admin', 'js', 'admin.js'), 'utf8');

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

function makeClassList() {
  const s = new Set();
  return {
    add: (...ns) => ns.forEach((n) => n && s.add(String(n))),
    remove: (...ns) => ns.forEach((n) => s.delete(String(n))),
    contains: (n) => s.has(String(n)),
    toggle: (n, f) => {
      const k = String(n);
      if (f === true) { s.add(k); return true; }
      if (f === false) { s.delete(k); return false; }
      if (s.has(k)) { s.delete(k); return false; }
      s.add(k);
      return true;
    },
  };
}

function makeEl(id = '') {
  return {
    id,
    value: '',
    textContent: '',
    hidden: false,
    disabled: false,
    checked: false,
    width: 1920,
    height: 1080,
    style: {},
    dataset: {},
    attributes: {},
    children: [],
    classList: makeClassList(),
    listeners: new Map(),
    set innerHTML(v) { if (v === '') { this.children = []; this.textContent = ''; } },
    get innerHTML() { return this.textContent; },
    appendChild(c) { this.children.push(c); return c; },
    addEventListener(t, fn) {
      if (!this.listeners.has(t)) this.listeners.set(t, []);
      this.listeners.get(t).push(fn);
    },
    dispatchEvent(t, ev = {}) {
      for (const fn of this.listeners.get(t) || []) fn(Object.assign({ target: this }, ev));
    },
    click() { if (!this.disabled) this.dispatchEvent('click'); },
    setAttribute(k, v) { this.attributes[k] = String(v); },
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attributes, k) ? this.attributes[k] : null; },
    removeAttribute(k) { delete this.attributes[k]; },
    querySelectorAll() { return []; },
    querySelector() { return null; },
    scrollIntoView() {},
    getContext() {
      return {
        beginPath() {}, moveTo() {}, lineTo() {}, stroke() {}, clearRect() {},
        lineCap: '', lineJoin: '', strokeStyle: '', lineWidth: 1,
      };
    },
  };
}

test('ChatCanvas/overlay: Hub mode works without window.OBSWebSocket, ?obs_hub=0 rolls back, beforeunload disconnects', async () => {
  MockEventSource.instances = [];
  const appliedEvents = [];
  const winListeners = new Map();
  let directConnected = 0;

  const els = new Map([
    ['shared-image', makeEl('shared-image')],
    ['annotate-canvas', makeEl('annotate-canvas')],
  ]);
  const sandbox = {
    console: { log() {}, warn() {}, error() {} },
    Promise, URL, URLSearchParams, encodeURIComponent,
    EventSource: MockEventSource,
    fetch: async () => ({ ok: true, status: 200, json: async () => ({ active: false, seq: 0 }) }),
    authFetch: async () => ({ ok: true, status: 200, json: async () => ({ active: false, seq: 0 }) }),
    setTimeout: () => 1,
    clearTimeout: () => {},
    document: {
      getElementById: (id) => els.get(id) || null,
    },
    location: { protocol: 'http:', host: 'localhost:8080', hostname: 'localhost', origin: 'http://localhost:8080', search: '' },
    addEventListener: (t, fn) => {
      if (!winListeners.has(t)) winListeners.set(t, []);
      winListeners.get(t).push(fn);
    },
    ChatCanvasAnnotate: {
      applyCustomEventToCanvas: (_ctx, _w, _h, raw) => appliedEvents.push(raw),
    },
    OBSWidgetsEnv: { API_BASE: '', configReady: Promise.resolve({ obs_hub_enabled: true }) },
    OBSWidgetsClient: {
      createManagedObsClient: () => ({ connect: () => { directConnected += 1; }, disconnect() {} }),
    },
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  // window.OBSWebSocket はあえて未定義にする (CDN 遮断下でも Hub 注記レイヤーが稼働すること)
  vm.runInNewContext(HUB_CLIENT_CODE, sandbox, { filename: 'shared/obs-hub-client.js' });
  vm.runInNewContext(CHATCANVAS_OVERLAY_CODE, sandbox, { filename: 'ChatCanvas/js/overlay.js' });
  await new Promise((r) => setImmediate(r));

  const hubEs = MockEventSource.instances.find((es) => es.url.startsWith('/api/obs/hub/stream'));
  assert.ok(hubEs, 'Hub SSE must open even when OBSWebSocket CDN global is missing');
  assert.equal(directConnected, 0);
  hubEs.triggerOpen();
  hubEs.emit('snapshot', { ok: true, state: 'connected', epoch: 1, seq: 1, last_error: null });
  hubEs.emit('custom_event', { epoch: 1, seq: 2, event_data: { type: 'ANNOTATE_STROKE' } });
  assert.equal(appliedEvents.length, 1);
  assert.equal(appliedEvents[0].type, 'ANNOTATE_STROKE');

  for (const fn of winListeners.get('beforeunload') || []) fn();
  assert.equal(hubEs.closed, true);

  // Phase 3: ?obs_hub=0 は無害に無視され、常に Hub 接続（直接接続しない）
  MockEventSource.instances = [];
  let rollbackDirect = 0;
  sandbox.location.search = '?obs_hub=0';
  sandbox.OBSWebSocket = function () {};
  sandbox.OBSWidgetsClient = {
    createManagedObsClient: () => ({ connect: () => { rollbackDirect += 1; }, disconnect() {} }),
  };
  vm.runInNewContext(CHATCANVAS_OVERLAY_CODE, sandbox, { filename: 'ChatCanvas/js/overlay.js' });
  assert.equal(MockEventSource.instances.filter((es) => es.url.startsWith('/api/obs/hub/stream')).length, 1);
  assert.equal(rollbackDirect, 0);
});

test('WebCanvas/overlay: Hub mode handles custom_event (draw_line/clear) and ?obs_hub=0 rolls back', async () => {
  MockEventSource.instances = [];
  const ops = [];
  const canvas = makeEl('canvas');
  canvas.getContext = () => ({
    beginPath: () => ops.push('begin'),
    moveTo: () => ops.push('move'),
    lineTo: () => ops.push('line'),
    stroke: () => ops.push('stroke'),
    clearRect: () => ops.push('clear'),
    lineCap: '', lineJoin: '', strokeStyle: '', lineWidth: 1,
  });
  let directConnected = 0;
  const winListeners = new Map();
  const sandbox = {
    console: { log() {}, warn() {}, error() {} },
    Promise, URL, URLSearchParams, encodeURIComponent,
    EventSource: MockEventSource,
    document: { getElementById: () => canvas },
    location: { protocol: 'http:', host: 'localhost:8080', hostname: 'localhost', origin: 'http://localhost:8080', search: '' },
    addEventListener: (t, fn) => {
      if (!winListeners.has(t)) winListeners.set(t, []);
      winListeners.get(t).push(fn);
    },
    setTimeout: () => 1,
    clearTimeout: () => {},
    OBSWidgetsEnv: { configReady: Promise.resolve({ obs_hub_enabled: true }) },
    OBSWidgetsClient: {
      createManagedObsClient: () => ({ connect: () => { directConnected += 1; }, disconnect() {} }),
    },
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  vm.runInNewContext(HUB_CLIENT_CODE, sandbox, { filename: 'shared/obs-hub-client.js' });
  vm.runInNewContext(WEBCANVAS_OVERLAY_CODE, sandbox, { filename: 'WebCanvas/js/overlay.js' });
  await new Promise((r) => setImmediate(r));

  assert.equal(MockEventSource.instances.length, 1);
  assert.equal(directConnected, 0);
  const es = MockEventSource.instances[0];
  es.triggerOpen();
  es.emit('snapshot', { ok: true, state: 'connected', epoch: 1, seq: 1, last_error: null });
  es.emit('custom_event', { epoch: 1, seq: 2, event_data: { type: 'draw_line', x1: 0, y1: 0, x2: 1, y2: 1, color: '#fff', width: 2 } });
  es.emit('custom_event', { epoch: 1, seq: 3, event_data: { type: 'clear' } });
  assert.ok(ops.includes('stroke'));
  assert.ok(ops.includes('clear'));
  for (const fn of winListeners.get('beforeunload') || []) fn();
  assert.equal(es.closed, true);

  MockEventSource.instances = [];
  sandbox.location.search = '?obs_hub=0';
  vm.runInNewContext(WEBCANVAS_OVERLAY_CODE, sandbox, { filename: 'WebCanvas/js/overlay.js' });
  assert.equal(MockEventSource.instances.length, 1);
  assert.equal(directConnected, 0);
});

test('KeyboardVisualizer/viewer: Hub mode broadcasts display state via command API + BroadcastChannel and clears notes on disconnect', async () => {
  MockEventSource.instances = [];
  const cmdCalls = [];
  const bcMessages = [];
  const els = new Map([
    ['keyboard-wrapper', makeEl('keyboard-wrapper')],
    ['white-keys', makeEl('white-keys')],
    ['black-keys', makeEl('black-keys')],
    ['chord-display', makeEl('chord-display')],
    ['chord-mode-badge', makeEl('chord-mode-badge')],
    ['chord-name', makeEl('chord-name')],
  ]);
  let directConnected = 0;

  const sandbox = {
    console: { log() {}, warn() {}, error() {} },
    Promise, URL, URLSearchParams, encodeURIComponent,
    Set, Map, Array, Math, Number, String, Boolean, Object, JSON,
    EventSource: MockEventSource,
    BroadcastChannel: class {
      constructor() { this.onmessage = null; }
      postMessage(msg) { bcMessages.push(msg); }
      close() {}
    },
    authFetch: async (url, opts) => {
      if (url === '/api/obs/hub/command') {
        cmdCalls.push(JSON.parse(opts.body));
      }
      return { ok: true, status: 200, json: async () => ({ ok: true, epoch: 1, data: {} }) };
    },
    setTimeout: () => 1,
    clearTimeout: () => {},
    addEventListener: () => {},
    document: {
      getElementById: (id) => els.get(id) || null,
      createElement: () => makeEl('div'),
    },
    location: { protocol: 'http:', host: 'localhost:8080', hostname: 'localhost', origin: 'http://localhost:8080', search: '' },
    OBSWidgetsEnv: { configReady: Promise.resolve({ obs_hub_enabled: true }) },
    OBSWidgetsClient: {
      createManagedObsClient: () => ({ connect: () => { directConnected += 1; }, disconnect() {} }),
    },
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  vm.runInNewContext(HUB_CLIENT_CODE, sandbox, { filename: 'shared/obs-hub-client.js' });
  vm.runInNewContext(KEYBOARD_VIEWER_CODE, sandbox, { filename: 'KeyboardVisualizer/js/viewer.js' });
  await new Promise((r) => setImmediate(r));

  assert.equal(MockEventSource.instances.length, 1);
  assert.equal(directConnected, 0);
  const es = MockEventSource.instances[0];
  es.triggerOpen();
  es.emit('snapshot', { ok: true, state: 'connected', epoch: 1, seq: 1, last_error: null });
  await new Promise((r) => setImmediate(r));

  assert.equal(cmdCalls.length, 1);
  assert.equal(cmdCalls[0].request_type, 'BroadcastCustomEvent');
  assert.equal(cmdCalls[0].request_data.eventData.type, 'KEYBOARD_DISPLAY_STATE');
  assert.equal(bcMessages.length, 1);

  // noteOn -> 非 connected 遷移で allNotesOff が走ること
  es.emit('custom_event', { epoch: 1, seq: 2, event_data: { type: 'KEYBOARD_MIDI', action: 'noteOn', note: 60 } });
  const c4 = els.get('white-keys').children.find((k) => k.dataset.note === 60);
  assert.equal(c4.classList.contains('active'), true);

  es.emit('connection_state', { epoch: 2, seq: 1, state: 'reconnecting', error: null });
  assert.equal(c4.classList.contains('active'), false);

  // Phase 3: ?obs_hub=0 は無害に無視され、常に Hub 接続（別 VM コンテキストで const OBS_CONFIG 再宣言を回避）
  MockEventSource.instances = [];
  let rollbackDirect = 0;
  const rbSandbox = {
    console: { log() {}, warn() {}, error() {} },
    Promise, URL, URLSearchParams, encodeURIComponent,
    Set, Map, Array, Math, Number, String, Boolean, Object, JSON,
    EventSource: MockEventSource,
    BroadcastChannel: class { constructor() { this.onmessage = null; } postMessage() {} close() {} },
    authFetch: async () => ({ ok: true, status: 200, json: async () => ({ ok: true, epoch: 1, data: {} }) }),
    setTimeout: () => 1,
    clearTimeout: () => {},
    addEventListener: () => {},
    document: { getElementById: (id) => makeEl(id), createElement: () => makeEl('div') },
    location: { protocol: 'http:', host: 'localhost:8080', hostname: 'localhost', origin: 'http://localhost:8080', search: '?obs_hub=0' },
    OBSWidgetsEnv: { configReady: Promise.resolve({ obs_hub_enabled: false }) },
    OBSWidgetsClient: {
      createManagedObsClient: () => ({ connect: () => { rollbackDirect += 1; }, disconnect() {} }),
    },
  };
  rbSandbox.window = rbSandbox;
  rbSandbox.globalThis = rbSandbox;
  vm.runInNewContext(HUB_CLIENT_CODE, rbSandbox, { filename: 'shared/obs-hub-client.js' });
  vm.runInNewContext(KEYBOARD_VIEWER_CODE, rbSandbox, { filename: 'KeyboardVisualizer/js/viewer.js' });
  assert.equal(MockEventSource.instances.length, 1);
  assert.equal(rollbackDirect, 0);
});

test('Admin ticker live sync: updates live view without clobbering dirty/focused draft, polls only on active visible ticker tab, handles ST-3 epoch', async () => {
  const elMap = new Map();
  const getEl = (id) => {
    if (!elMap.has(id)) {
      const el = makeEl(id);
      if (id === 'ticker-speed-range') el.value = '80';
      elMap.set(id, el);
    }
    return elMap.get(id);
  };

  const tabBtns = ['dashboard', 'integrations', 'styles', 'ticker', 'common'].map((name) => {
    const b = makeEl(`tab-btn-${name}`);
    b.dataset = { tab: name };
    return b;
  });
  const tabPanes = ['dashboard', 'integrations', 'styles', 'ticker', 'common'].map((name) => makeEl(`tab-${name}`));

  const docListeners = new Map();
  const winListeners = new Map();
  const bcInstances = new Map();
  const intervals = [];
  const pendingConfigResolvers = [];
  let serverConfig = {
    current_ticker: '初期文面',
    ticker_speed: 80,
    configured_widgets: {},
    config_status: { status: 'ok' },
    widget_styles: {},
    ticker_presets: [{ label: '開始', msg: '開始挨拶' }, { label: '通常', msg: '通常挨拶' }],
  };

  class MockBC {
    constructor(name) {
      this.name = name;
      this.onmessage = null;
      if (!bcInstances.has(name)) bcInstances.set(name, []);
      bcInstances.get(name).push(this);
    }
    postMessage(data) {
      for (const inst of bcInstances.get(this.name) || []) {
        if (inst !== this && typeof inst.onmessage === 'function') {
          inst.onmessage({ data });
        }
      }
    }
    close() {}
  }

  let fetchConfigMode = 'immediate';
  const doc = {
    hidden: false,
    activeElement: null,
    getElementById: getEl,
    createElement: (tag) => makeEl(tag),
    createTextNode: (t) => ({ data: String(t), textContent: String(t) }),
    querySelectorAll: (sel) => (sel === '.tab-btn' ? tabBtns : sel === '.tab-pane' ? tabPanes : []),
    querySelector: () => null,
    addEventListener: (t, fn) => {
      if (!docListeners.has(t)) docListeners.set(t, []);
      docListeners.get(t).push(fn);
    },
  };

  const sandbox = {
    console: { log() {}, warn() {}, error() {} },
    Promise, JSON, Math, Number, String, Boolean, Array, Object, Map, Set, Date, RegExp, Error,
    parseInt, isFinite: Number.isFinite, encodeURIComponent,
    document: doc,
    BroadcastChannel: MockBC,
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    setTimeout: () => 1,
    clearTimeout: () => {},
    setInterval: (fn, ms) => {
      const h = { fn, ms, cleared: false };
      intervals.push(h);
      return h;
    },
    clearInterval: (h) => { if (h) h.cleared = true; },
    location: { hostname: 'localhost', port: '8080', origin: 'http://localhost:8080', hash: '' },
    addEventListener: (t, fn) => {
      if (!winListeners.has(t)) winListeners.set(t, []);
      winListeners.get(t).push(fn);
    },
    authFetch: async (url, opts = {}) => {
      if (url === '/api/config') {
        if (fetchConfigMode === 'deferred') {
          return new Promise((resolve) => pendingConfigResolvers.push(resolve));
        }
        const snap = Object.assign({}, serverConfig);
        return { ok: true, status: 200, json: async () => snap };
      }
      if (url === '/api/twitch/save-config') {
        const body = JSON.parse(opts.body || '{}');
        Object.assign(serverConfig, body);
        return { ok: true, status: 200, json: async () => ({ status: 'ok' }) };
      }
      if (url === '/api/obs/status') {
        return { ok: true, status: 200, json: async () => ({ status: 'ok', connected: false }) };
      }
      return { ok: true, status: 200, json: async () => ({}) };
    },
    fetch: async () => ({ ok: true, status: 200, json: async () => ({}) }),
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  vm.runInNewContext(ADMIN_CODE, sandbox, { filename: 'Admin/js/admin.js' });
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));

  assert.equal(getEl('ticker-live-current-text').textContent, '初期文面');
  assert.equal(getEl('ticker-text-input').value, '初期文面');
  // dashboard タブ中は 3000ms ポーリングを起動しない
  assert.equal(intervals.filter((i) => !i.cleared && i.ms === 3000).length, 0);

  // ticker タブ切替でポーリング開始
  const tickerTabBtn = tabBtns.find((b) => b.dataset.tab === 'ticker');
  tickerTabBtn.click();
  await new Promise((r) => setImmediate(r));
  const activePollers = intervals.filter((i) => !i.cleared && i.ms === 3000);
  assert.equal(activePollers.length, 1);

  // 外部更新（OBS CEF 保存想定）-> 3000ms ポーリングでリロードなし同期
  serverConfig.current_ticker = 'シーン切替文面';
  serverConfig.ticker_speed = 110;
  activePollers[0].fn();
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  assert.equal(getEl('ticker-live-current-text').textContent, 'シーン切替文面');
  assert.equal(getEl('ticker-live-current-speed').textContent, '110');
  assert.equal(getEl('ticker-text-input').value, 'シーン切替文面');
  assert.equal(getEl('ticker-speed-range').value, '110');

  // T2: 編集中 (dirty) の入力欄は外部更新で上書きされない（ライブ表示領域のみ更新）
  const textInput = getEl('ticker-text-input');
  textInput.value = '編集中ドラフト';
  textInput.dispatchEvent('input');
  serverConfig.current_ticker = '外部更新文面2';
  activePollers[0].fn();
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  assert.equal(getEl('ticker-live-current-text').textContent, '外部更新文面2');
  assert.equal(textInput.value, '編集中ドラフト');

  // 適用ボタン押下で dirty 解除 & サーバー最新表示も更新
  getEl('btn-ticker-apply').click();
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  assert.equal(
    getEl('ticker-live-current-text').textContent,
    '編集中ドラフト',
    `toast=${getEl('toast-banner').textContent}`
  );

  // ST-3: 遅延した /api/config 応答がより新しい BroadcastChannel 更新を上書きしない
  fetchConfigMode = 'deferred';
  activePollers[0].fn();
  const extBc = new MockBC('stream_ticker_broadcast_v1');
  extBc.postMessage({ type: 'UPDATE_TICKER', text: '最新BC文面', speed: 140 });
  assert.equal(getEl('ticker-live-current-text').textContent, '最新BC文面');
  pendingConfigResolvers[0]({
    ok: true,
    status: 200,
    json: async () => ({ current_ticker: '古い応答文面', ticker_speed: 60 }),
  });
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  assert.equal(getEl('ticker-live-current-text').textContent, '最新BC文面');
  assert.equal(getEl('ticker-live-current-speed').textContent, '140');

  // hidden / 他タブ切替でポーリング停止
  doc.hidden = true;
  for (const fn of docListeners.get('visibilitychange') || []) fn();
  assert.equal(intervals.filter((i) => !i.cleared && i.ms === 3000).length, 0);

  doc.hidden = false;
  for (const fn of docListeners.get('visibilitychange') || []) fn();
  assert.equal(intervals.filter((i) => !i.cleared && i.ms === 3000).length, 1);

  tabBtns.find((b) => b.dataset.tab === 'dashboard').click();
  assert.equal(intervals.filter((i) => !i.cleared && i.ms === 3000).length, 0);
});

test('Issue #197: KeyboardVisualizer/viewer works over Hub WebSocket and clears notes via ui.sseConnected alias on WS disconnect', async () => {
  const wsInstances = [];
  class MockWs {
    constructor(url) {
      this.url = String(url);
      this.readyState = 0;
      this.closed = false;
      this.onopen = null;
      this.onmessage = null;
      this.onerror = null;
      this.onclose = null;
      wsInstances.push(this);
    }
    send() {}
    triggerOpen() {
      this.readyState = 1;
      if (this.onopen) this.onopen();
    }
    emit(event, data) {
      if (this.onmessage) this.onmessage({ data: JSON.stringify({ event, data }) });
    }
    triggerClose(code = 1006) {
      this.readyState = 3;
      this.closed = true;
      if (this.onclose) this.onclose({ code, reason: '' });
    }
    close() {
      this.readyState = 3;
      this.closed = true;
    }
  }

  const els = new Map([
    ['keyboard-wrapper', makeEl('keyboard-wrapper')],
    ['white-keys', makeEl('white-keys')],
    ['black-keys', makeEl('black-keys')],
    ['chord-display', makeEl('chord-display')],
    ['chord-mode-badge', makeEl('chord-mode-badge')],
    ['chord-name', makeEl('chord-name')],
  ]);
  const sandbox = {
    console: { log() {}, warn() {}, error() {} },
    Promise, URL, URLSearchParams, encodeURIComponent,
    Set, Map, Array, Math, Number, String, Boolean, Object, JSON,
    WebSocket: MockWs,
    BroadcastChannel: class { constructor() { this.onmessage = null; } postMessage() {} close() {} },
    authFetch: async () => ({ ok: true, status: 200, json: async () => ({ ok: true, epoch: 1, data: {} }) }),
    setTimeout: () => 1,
    clearTimeout: () => {},
    addEventListener: () => {},
    document: { getElementById: (id) => els.get(id) || null, createElement: () => makeEl('div') },
    location: { protocol: 'http:', host: 'localhost:8080', hostname: 'localhost', origin: 'http://localhost:8080', search: '' },
    OBSWidgetsEnv: { configReady: Promise.resolve({ obs_hub_enabled: true }) },
    OBSWidgetsClient: { createManagedObsClient: () => ({ connect() {}, disconnect() {} }) },
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  vm.runInNewContext(HUB_CLIENT_CODE, sandbox, { filename: 'shared/obs-hub-client.js' });
  vm.runInNewContext(KEYBOARD_VIEWER_CODE, sandbox, { filename: 'KeyboardVisualizer/js/viewer.js' });
  await new Promise((r) => setImmediate(r));

  assert.equal(wsInstances.length, 1);
  assert.equal(wsInstances[0].url, 'ws://localhost:8080/api/obs/hub/ws?events=custom_event');
  wsInstances[0].triggerOpen();
  wsInstances[0].emit('snapshot', { ok: true, state: 'connected', epoch: 1, seq: 1, last_error: null });
  wsInstances[0].emit('custom_event', { epoch: 1, seq: 2, event_data: { type: 'KEYBOARD_MIDI', action: 'noteOn', note: 60 } });
  const c4 = els.get('white-keys').children.find((k) => k.dataset.note === 60);
  assert.equal(c4.classList.contains('active'), true);

  // WS 切断 -> ui.sseConnected=false (後方互換エイリアス) により allNotesOff が動作すること
  wsInstances[0].triggerClose(1006);
  assert.equal(c4.classList.contains('active'), false);
});

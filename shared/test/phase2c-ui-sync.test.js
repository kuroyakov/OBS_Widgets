'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const REPO_ROOT = path.resolve(__dirname, '..', '..');
const HUB_CLIENT_CODE = fs.readFileSync(path.join(REPO_ROOT, 'shared', 'obs-hub-client.js'), 'utf8');
const JIMAKU_CODE = fs.readFileSync(path.join(REPO_ROOT, 'CommentViewer', 'js', 'translator-jimaku.js'), 'utf8');
const STREAMER_CODE = fs.readFileSync(path.join(REPO_ROOT, 'CommentViewer', 'js', 'streamer-mode.js'), 'utf8');
const CHATCANVAS_BLUR_CODE = fs.readFileSync(path.join(REPO_ROOT, 'ChatCanvas', 'js', 'blur.js'), 'utf8');
const CHATCANVAS_ANNOTATE_CODE = fs.readFileSync(path.join(REPO_ROOT, 'ChatCanvas', 'js', 'annotate.js'), 'utf8');
const CHATCANVAS_PAD_CODE = fs.readFileSync(path.join(REPO_ROOT, 'ChatCanvas', 'js', 'pad.js'), 'utf8');

class MockHubWebSocket {
  constructor(url) {
    this.url = url;
    this.readyState = 0;
    this.closed = false;
    this.sent = [];
    this.onopen = null;
    this.onmessage = null;
    this.onerror = null;
    this.onclose = null;
    MockHubWebSocket.instances.push(this);
  }
  send(data) {
    this.sent.push(String(data));
  }
  triggerOpen() {
    this.readyState = 1;
    if (typeof this.onopen === 'function') this.onopen({});
  }
  emit(event, data) {
    if (typeof this.onmessage === 'function') {
      this.onmessage({ data: JSON.stringify({ event, data }) });
    }
  }
  triggerClose(code = 1006, reason = '') {
    this.readyState = 3;
    this.closed = true;
    if (typeof this.onclose === 'function') this.onclose({ code, reason });
  }
  close(code = 1000, reason = '') {
    this.readyState = 3;
    this.closed = true;
    if (typeof this.onclose === 'function') this.onclose({ code, reason });
  }
}
MockHubWebSocket.OPEN = 1;
MockHubWebSocket.instances = [];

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

function makeEl(id = '', tag = 'div') {
  return {
    id,
    tagName: String(tag).toUpperCase(),
    value: '',
    textContent: '',
    title: '',
    className: '',
    src: '',
    hidden: false,
    disabled: false,
    checked: false,
    width: 1920,
    height: 1080,
    clientWidth: 960,
    clientHeight: 540,
    style: {
      setProperty(k, v) { this[k] = String(v); },
    },
    dataset: {},
    attributes: {},
    children: [],
    classList: makeClassList(),
    listeners: new Map(),
    set innerHTML(v) { if (v === '') { this.children = []; this.textContent = ''; } },
    get innerHTML() { return this.textContent; },
    get options() { return this.children; },
    appendChild(c) {
      this.children.push(c);
      if (this.tagName === 'SELECT' && !this.value && c && typeof c.value === 'string') {
        this.value = c.value;
      }
      return c;
    },
    insertBefore(c) { this.children.unshift(c); return c; },
    removeChild(c) { this.children = this.children.filter((x) => x !== c); },
    addEventListener(t, fn) {
      if (!this.listeners.has(t)) this.listeners.set(t, []);
      this.listeners.get(t).push(fn);
    },
    removeEventListener() {},
    dispatchEvent(t, ev = {}) {
      for (const fn of this.listeners.get(t) || []) fn(Object.assign({ target: this, preventDefault() {} }, ev));
    },
    click() { if (!this.disabled) this.dispatchEvent('click'); },
    focus() {},
    setPointerCapture() {},
    releasePointerCapture() {},
    getBoundingClientRect() { return { left: 0, top: 0, width: 960, height: 540 }; },
    setAttribute(k, v) { this.attributes[k] = String(v); },
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attributes, k) ? this.attributes[k] : null; },
    removeAttribute(k) { delete this.attributes[k]; },
    querySelectorAll() { return []; },
    querySelector() { return null; },
    scrollIntoView() {},
    getContext() {
      return {
        beginPath() {}, moveTo() {}, lineTo() {}, stroke() {}, fill() {},
        clearRect() {}, fillRect() {}, strokeRect() {}, drawImage() {},
        save() {}, restore() {}, translate() {}, scale() {}, clip() {}, rect() {},
        lineCap: '', lineJoin: '', strokeStyle: '', fillStyle: '', lineWidth: 1,
        globalAlpha: 1, imageSmoothingEnabled: true,
      };
    },
    toBlob(cb) { cb(new Blob(['fake'], { type: 'image/jpeg' })); },
  };
}

function flushMicrotasks() {
  return new Promise((r) => setImmediate(r)).then(() => new Promise((r) => setImmediate(r)));
}

function createCommentViewerHarness({ search = '?mode=streamer', configReadyData = { obs_hub_enabled: true } } = {}) {
  MockHubWebSocket.instances = [];
  const winListeners = new Map();
  const els = new Map();
  const getEl = (id, tag = 'div') => {
    if (!els.has(id)) els.set(id, makeEl(id, tag));
    return els.get(id);
  };
  getEl('viewer-stage');
  getEl('lbl-jimaku-lang');
  getEl('btn-reset-jimaku-lang', 'button');

  const directCalls = [];
  let directConnectCount = 0;
  let directListeners = {};
  const directInstance = {
    on(ev, fn) { directListeners[ev] = fn; },
    call(method, data) {
      directCalls.push({ method, data });
      return Promise.resolve({});
    },
  };
  const cmdCalls = [];
  const subtitleLangPosts = [];

  const doFetch = async (url, init = {}) => {
    const u = String(url);
    if (u.endsWith('/api/obs/hub/command')) {
      const parsed = JSON.parse(init.body || '{}');
      cmdCalls.push(parsed);
      return {
        ok: true,
        status: 200,
        json: async () => ({ ok: true, epoch: 1, data: {} }),
      };
    }
    if (u.endsWith('/api/subtitle/lang')) {
      subtitleLangPosts.push(JSON.parse(init.body || '{}'));
      return { ok: true, status: 200, json: async () => ({ ok: true }) };
    }
    if (u.endsWith('/api/away-state')) {
      return { ok: true, status: 200, json: async () => ({ active: false }) };
    }
    if (u.endsWith('/api/health') || u.includes('/status')) {
      return { ok: true, status: 200, json: async () => ({ ok: true }) };
    }
    return { ok: true, status: 200, json: async () => ({}) };
  };

  const sandbox = {
    console: { log() {}, info() {}, warn() {}, error() {} },
    Promise, URL, URLSearchParams, encodeURIComponent, JSON, Date, Math, Set, Map, WeakSet,
    WebSocket: MockHubWebSocket,
    fetch: doFetch,
    authFetch: doFetch,
    API_BASE: '',
    VIEWER_MODE: {
      isStreamer: search.includes('mode=streamer'),
      allowJimakuSync: true,
      allowChromeTranslateBridge: true,
    },
    setLog() {},
    setTimeout: (fn, ms) => {
      const id = setTimeout(fn, Math.min(ms, 5000));
      if (id && typeof id.unref === 'function') id.unref();
      return id;
    },
    clearTimeout,
    setInterval: () => 1,
    clearInterval: () => {},
    location: { protocol: 'http:', host: '127.0.0.1:8080', hostname: '127.0.0.1', origin: 'http://127.0.0.1:8080', search },
    OBSWidgetsEnv: {
      OBS_SCENE_NAMES: { intermission: 'Break' },
      configReady: Promise.resolve(configReadyData),
    },
    OBS_LOCAL_ENV: {},
    OBSWidgetsClient: {
      createManagedObsClient(opts) {
        const obj = {
          instance: directInstance,
          connected: false,
          connect() {
            directConnectCount += 1;
            obj.connected = true;
            if (typeof opts.setupListeners === 'function') opts.setupListeners(directInstance);
            if (typeof opts.onConnected === 'function') opts.onConnected(directInstance);
          },
          disconnect() {
            obj.connected = false;
            if (typeof opts.onDisconnected === 'function') opts.onDisconnected();
          },
        };
        return obj;
      },
    },
    document: {
      hidden: false,
      body: makeEl('body', 'body'),
      createElement: (tag) => makeEl('', tag),
      getElementById: (id) => {
        if (els.has(id)) return els.get(id);
        const find = (node) => {
          if (!node) return null;
          if (node.id === id) return node;
          for (const ch of node.children || []) {
            const hit = find(ch);
            if (hit) return hit;
          }
          return null;
        };
        return find(sandbox.document.body);
      },
      addEventListener() {},
      querySelectorAll: () => [],
    },
    addEventListener(type, fn) {
      if (!winListeners.has(type)) winListeners.set(type, []);
      winListeners.get(type).push(fn);
    },
    removeEventListener() {},
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;

  vm.runInNewContext(HUB_CLIENT_CODE, sandbox, { filename: 'shared/obs-hub-client.js' });
  vm.runInNewContext(JIMAKU_CODE, sandbox, { filename: 'CommentViewer/js/translator-jimaku.js' });
  vm.runInNewContext(STREAMER_CODE, sandbox, { filename: 'CommentViewer/js/streamer-mode.js' });

  return {
    sandbox,
    els,
    cmdCalls,
    directCalls,
    subtitleLangPosts,
    getDirectConnectCount: () => directConnectCount,
    triggerBeforeUnload: () => {
      for (const fn of winListeners.get('beforeunload') || []) fn();
    },
  };
}

test('Phase 2c CommentViewer: translator-jimaku and StreamerMode share ONE Hub WS and avoid direct OBS WS', async () => {
  const h = createCommentViewerHarness({ search: '?mode=streamer' });
  await flushMicrotasks();

  // 単一 Hub WS のみ張り、直接 OBS WS は起動しないこと
  assert.equal(MockHubWebSocket.instances.length, 1);
  assert.equal(h.getDirectConnectCount(), 0);
  const ws = MockHubWebSocket.instances[0];
  assert.ok(ws.url.includes('custom_event'));
  assert.ok(ws.url.includes('scene_changed'));

  ws.triggerOpen();
  ws.emit('snapshot', {
    ok: true,
    state: 'connected',
    epoch: 1,
    seq: 1,
    current_program_scene: 'Live Main',
    scenes: ['Live Main', 'Break'],
    stream: { active: true, duration_ms: 1000 },
    last_error: null,
  });
  await flushMicrotasks();

  // StreamerMode が共有 Hub から状態を受け取る
  assert.equal(h.sandbox.StreamerMode.getState().obsTransportMode, 'hub');
  assert.equal(h.sandbox.StreamerMode.getState().obsConnected, true);
  assert.equal(h.sandbox.document.getElementById('sm-scene').textContent, 'Scene: Live Main');
  ws.emit('scene_changed', { epoch: 1, seq: 2, scene_name: 'Chat Scene' });
  assert.equal(h.sandbox.document.getElementById('sm-scene').textContent, 'Scene: Chat Scene');

  // 翻訳ブリッジ (obs-chrome-translate-v1): Hub BroadcastCustomEvent 送信 -> custom_event で応答解決
  const bridgePromise = h.sandbox.translateViaChromeExtensionBridge('hello world', 'EN', 500);
  await flushMicrotasks();
  const reqCmd = h.cmdCalls.find(
    (c) => c.request_type === 'BroadcastCustomEvent' && c.request_data?.eventData?.realm === 'obs-chrome-translate-v1'
  );
  assert.ok(reqCmd, 'expected CHROME_TRANSLATE_REQ via Hub command');
  ws.emit('custom_event', {
    epoch: 1,
    seq: 3,
    event_data: {
      realm: 'obs-chrome-translate-v1',
      type: 'CHROME_TRANSLATE_RES',
      reqId: reqCmd.request_data.eventData.reqId,
      translatedText: 'こんにちは世界',
    },
  });
  const bridgeRes = await bridgePromise;
  assert.equal(bridgeRes.translatedText, 'こんにちは世界');

  // jimakuChan 言語通知も Hub 経由で送信されること
  await h.sandbox.notifyForeignCommentToJimakuChan('ko', false);
  await flushMicrotasks();
  const langCmd = h.cmdCalls.find(
    (c) => c.request_type === 'BroadcastCustomEvent' && c.request_data?.eventData?.realm === 'obs-subtitle-lang-v1'
  );
  assert.ok(langCmd);
  assert.equal(langCmd.request_data.eventData.lang, 'ko');
  assert.equal(h.getDirectConnectCount(), 0);

  // StreamerMode.destroy() は共有 Hub を切断せず、beforeunload で切断されること
  h.sandbox.StreamerMode.destroy();
  assert.equal(ws.closed, false);
  h.triggerBeforeUnload();
  assert.equal(ws.closed, true);
});

test('Phase 2c CommentViewer: ?obs_hub=0 rolls back and 4001 falls back to direct mode', async () => {
  const hRoll = createCommentViewerHarness({ search: '?mode=streamer&obs_hub=0' });
  await flushMicrotasks();
  assert.equal(MockHubWebSocket.instances.length, 0);
  assert.equal(hRoll.getDirectConnectCount(), 1);
  assert.equal(hRoll.sandbox.StreamerMode.getState().obsTransportMode, 'direct');

  const hFallback = createCommentViewerHarness({ search: '?mode=streamer' });
  await flushMicrotasks();
  assert.equal(MockHubWebSocket.instances.length, 1);
  assert.equal(hFallback.getDirectConnectCount(), 0);
  MockHubWebSocket.instances[0].triggerClose(4001, 'unauthorized');
  await flushMicrotasks();
  assert.equal(hFallback.getDirectConnectCount(), 1);
  assert.equal(hFallback.sandbox.StreamerMode.getState().obsTransportMode, 'direct');
});

function createChatCanvasPadHarness({
  search = '',
  configReadyData = { obs_hub_enabled: true },
  screenshotHandler = null,
} = {}) {
  MockHubWebSocket.instances = [];
  const winListeners = new Map();
  const els = new Map();
  const getEl = (id, tag = 'div') => {
    if (!els.has(id)) els.set(id, makeEl(id, tag));
    return els.get(id);
  };
  [
    ['btn-pad-share', 'button'], ['btn-pad-annotate', 'button'],
    ['share-tools-group'], ['annotate-tools-group'],
    ['select-source', 'select'], ['btn-fav-source', 'button'], ['btn-filter-source', 'button'],
    ['btn-capture', 'button'], ['btn-auto-sync', 'button'], ['btn-annotate-capture', 'button'],
    ['status-pill'], ['btn-api-token', 'button'],
    ['btn-mode-hide', 'button'], ['btn-mode-reveal', 'button'], ['select-blur-style', 'select'],
    ['btn-undo', 'button'], ['btn-redo', 'button'], ['btn-clear-blur', 'button'], ['btn-pii-check', 'button'],
    ['blur-count'], ['btn-annotate-undo', 'button'], ['btn-annotate-redo', 'button'], ['btn-annotate-clear', 'button'],
    ['pii-bar'], ['pii-summary'], ['pii-reveal-warning'], ['btn-pii-weak', 'button'], ['btn-pii-clear', 'button'],
    ['share-status-pill'], ['draft-dirty-badge'], ['btn-share', 'button'], ['btn-unshare', 'button'],
    ['notice-bar'], ['canvas-container'], ['canvas-stage'], ['preview-canvas', 'canvas'],
    ['empty-guide'], ['annotate-stage'], ['annotate-bg-image', 'img'],
    ['annotate-draw-canvas', 'canvas'], ['annotate-preview-canvas', 'canvas'],
    ['token-modal'], ['token-modal-form', 'form'], ['api-token-input', 'input'],
    ['token-modal-msg'], ['btn-token-close', 'button'],
  ].forEach(([id, tag]) => getEl(id, tag));
  els.get('token-modal').hidden = true;
  els.get('token-modal-msg').hidden = true;

  const cmdCalls = [];
  const screenshotCalls = [];
  const directCalls = [];
  let directConnectCount = 0;

  const doFetch = async (url, init = {}) => {
    const u = String(url);
    if (u.endsWith('/api/chatcanvas/state')) {
      return { ok: true, status: 200, json: async () => ({ active: false, seq: 0, width: 0, height: 0 }) };
    }
    if (u.endsWith('/api/obs/hub/command')) {
      const body = JSON.parse(init.body || '{}');
      cmdCalls.push(body);
      if (body.request_type === 'GetInputList') {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            ok: true,
            epoch: 1,
            data: { inputs: [{ inputName: 'MainCam', inputKind: 'video_capture_device' }] },
          }),
        };
      }
      return { ok: true, status: 200, json: async () => ({ ok: true, epoch: 1, data: {} }) };
    }
    if (u.endsWith('/api/obs/screenshot')) {
      const body = JSON.parse(init.body || '{}');
      screenshotCalls.push(body);
      if (typeof screenshotHandler === 'function') {
        return screenshotHandler(body);
      }
      return {
        ok: true,
        status: 200,
        json: async () => ({
          ok: true,
          image_data: 'data:image/jpeg;base64,FAKEIMG',
          image_format: 'jpeg',
        }),
      };
    }
    return { ok: true, status: 200, json: async () => ({}) };
  };

  const directInstance = {
    call(method, data) {
      directCalls.push({ method, data });
      if (method === 'GetInputList') {
        return Promise.resolve({ inputs: [{ inputName: 'DirectCam', inputKind: 'video_capture_device' }] });
      }
      return Promise.resolve({ imageData: 'data:image/jpeg;base64,DIRECT' });
    },
  };

  class MockImage {
    constructor() {
      this.onload = null;
      this.onerror = null;
      this.naturalWidth = 1280;
      this.naturalHeight = 720;
    }
    set src(val) {
      this._src = val;
      if (typeof this.onload === 'function') {
        setImmediate(() => this.onload());
      }
    }
    get src() { return this._src; }
  }

  const sandbox = {
    console: { log() {}, info() {}, warn() {}, error() {} },
    Promise, URL, URLSearchParams, encodeURIComponent, JSON, Date, Math, Set, Map,
    Array, Object, Number, String, Boolean, Error,
    Image: MockImage,
    WebSocket: MockHubWebSocket,
    fetch: doFetch,
    authFetch: doFetch,
    getWidgetApiToken: async () => 'tok-test',
    setWidgetApiToken: () => {},
    localStorage: {
      _m: new Map(),
      getItem(k) { return this._m.has(k) ? this._m.get(k) : null; },
      setItem(k, v) { this._m.set(k, String(v)); },
    },
    setTimeout: () => 1,
    clearTimeout: () => {},
    setInterval: () => 1,
    clearInterval: () => {},
    getComputedStyle: () => ({ paddingLeft: '0', paddingRight: '0', paddingTop: '0', paddingBottom: '0' }),
    location: { protocol: 'http:', host: '127.0.0.1:8080', hostname: '127.0.0.1', origin: 'http://127.0.0.1:8080', search },
    OBSWidgetsEnv: {
      configReady: Promise.resolve(configReadyData),
    },
    OBS_LOCAL_ENV: {},
    OBSWidgetsClient: {
      createManagedObsClient(opts) {
        return {
          connect() {
            directConnectCount += 1;
            if (typeof opts.onConnected === 'function') opts.onConnected(directInstance);
          },
          resetPasswordCache() {},
        };
      },
    },
    document: {
      hidden: false,
      createElement: (tag) => makeEl('', tag),
      getElementById: (id) => els.get(id) || null,
      querySelectorAll: () => [],
      addEventListener() {},
    },
    addEventListener(type, fn) {
      if (!winListeners.has(type)) winListeners.set(type, []);
      winListeners.get(type).push(fn);
    },
    removeEventListener() {},
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;

  vm.runInNewContext(HUB_CLIENT_CODE, sandbox, { filename: 'shared/obs-hub-client.js' });
  vm.runInNewContext(CHATCANVAS_BLUR_CODE, sandbox, { filename: 'ChatCanvas/js/blur.js' });
  vm.runInNewContext(CHATCANVAS_ANNOTATE_CODE, sandbox, { filename: 'ChatCanvas/js/annotate.js' });
  vm.runInNewContext(CHATCANVAS_PAD_CODE, sandbox, { filename: 'ChatCanvas/js/pad.js' });

  return {
    sandbox,
    els,
    cmdCalls,
    screenshotCalls,
    directCalls,
    getDirectConnectCount: () => directConnectCount,
    triggerBeforeUnload: () => {
      for (const fn of winListeners.get('beforeunload') || []) fn();
    },
  };
}

test('Phase 2c ChatCanvas/pad: Hub mode routes GetInputList/Broadcast via Hub and screenshot via /api/obs/screenshot', async () => {
  const h = createChatCanvasPadHarness();
  await flushMicrotasks();

  assert.equal(MockHubWebSocket.instances.length, 1);
  assert.equal(h.getDirectConnectCount(), 0);
  const ws = MockHubWebSocket.instances[0];
  ws.triggerOpen();
  ws.emit('snapshot', { ok: true, state: 'connected', epoch: 1, seq: 1, last_error: null });
  await flushMicrotasks();

  // 接続時に GetInputList が Hub 経由で呼ばれ、ソースが選択される
  assert.equal(h.els.get('status-pill').textContent, '接続完了');
  assert.ok(h.cmdCalls.some((c) => c.request_type === 'GetInputList'));
  assert.equal(h.els.get('select-source').value, 'MainCam');
  assert.equal(h.els.get('btn-capture').disabled, false);

  // 手動キャプチャは POST /api/obs/screenshot を使い、direct obs.call は一切呼ばれない
  h.els.get('btn-capture').click();
  await flushMicrotasks();
  assert.equal(h.screenshotCalls.length, 1);
  assert.equal(h.screenshotCalls[0].source_name, 'MainCam');
  assert.equal(h.screenshotCalls[0].image_format, 'jpeg');
  assert.equal(h.directCalls.length, 0);

  // ST-2: config_corrupt で無効化 -> 修復後 connected で復帰 & GetInputList 再取得
  const inputCallsBefore = h.cmdCalls.filter((c) => c.request_type === 'GetInputList').length;
  ws.emit('snapshot', { ok: true, state: 'config_corrupt', epoch: 2, seq: 1, last_error: { category: 'config_corrupt' } });
  await flushMicrotasks();
  assert.equal(h.els.get('status-pill').textContent, '設定破損');
  assert.equal(h.els.get('btn-capture').disabled, true);

  ws.emit('snapshot', { ok: true, state: 'connected', epoch: 3, seq: 1, last_error: null });
  await flushMicrotasks();
  assert.equal(h.els.get('status-pill').textContent, '接続完了');
  assert.equal(h.els.get('btn-capture').disabled, false);
  assert.equal(h.cmdCalls.filter((c) => c.request_type === 'GetInputList').length, inputCallsBefore + 1);

  h.triggerBeforeUnload();
  assert.equal(ws.closed, true);
});

test('Phase 2c ChatCanvas/pad: screenshot 401 opens token modal and ?obs_hub=0 rolls back to direct', async () => {
  const hAuth = createChatCanvasPadHarness({
    screenshotHandler: async () => ({
      ok: false,
      status: 401,
      json: async () => ({ ok: false, error: { category: 'unauthorized' } }),
    }),
  });
  await flushMicrotasks();
  const ws = MockHubWebSocket.instances[0];
  ws.triggerOpen();
  ws.emit('snapshot', { ok: true, state: 'connected', epoch: 1, seq: 1, last_error: null });
  await flushMicrotasks();
  hAuth.els.get('btn-capture').click();
  await flushMicrotasks();
  assert.equal(hAuth.els.get('token-modal').hidden, false);

  const hRoll = createChatCanvasPadHarness({ search: '?obs_hub=0' });
  await flushMicrotasks();
  assert.equal(MockHubWebSocket.instances.length, 0);
  assert.equal(hRoll.getDirectConnectCount(), 1);
  assert.ok(hRoll.directCalls.some((c) => c.method === 'GetInputList'));
});

test('Phase 2c ChatCanvas/pad: Hub WS 4001 stays in hub mode, opens token modal, and retries hub on submit', async () => {
  const h = createChatCanvasPadHarness();
  await flushMicrotasks();

  assert.equal(MockHubWebSocket.instances.length, 1);
  assert.equal(h.getDirectConnectCount(), 0);
  const ws1 = MockHubWebSocket.instances[0];
  ws1.triggerClose(4001, 'unauthorized');
  await flushMicrotasks();

  // Does NOT fall back to direct OBS WS on unauthorized
  assert.equal(h.getDirectConnectCount(), 0);
  assert.equal(h.els.get('status-pill').textContent, '認証エラー');
  assert.equal(h.els.get('token-modal').hidden, false);

  // Submitting token retries Hub WS instead of direct OBS WS
  h.els.get('api-token-input').value = 'wrong-token';
  h.els.get('token-modal-form').dispatchEvent('submit');
  await flushMicrotasks();

  assert.equal(h.getDirectConnectCount(), 0);
  assert.equal(MockHubWebSocket.instances.length, 2);
  const ws2 = MockHubWebSocket.instances[1];
  ws2.triggerClose(4001, 'unauthorized');
  await flushMicrotasks();

  // Second 4001 re-opens token modal and stays in Hub mode
  assert.equal(h.getDirectConnectCount(), 0);
  assert.equal(h.els.get('status-pill').textContent, '認証エラー');
  assert.equal(h.els.get('token-modal').hidden, false);

  // Submitting valid token connects via Hub
  h.els.get('api-token-input').value = 'valid-token';
  h.els.get('token-modal-form').dispatchEvent('submit');
  await flushMicrotasks();

  assert.equal(h.getDirectConnectCount(), 0);
  assert.equal(MockHubWebSocket.instances.length, 3);
  const ws3 = MockHubWebSocket.instances[2];
  ws3.triggerOpen();
  ws3.emit('snapshot', { ok: true, state: 'connected', epoch: 1, seq: 1, last_error: null });
  await flushMicrotasks();

  assert.equal(h.els.get('status-pill').textContent, '接続完了');
  assert.equal(h.els.get('select-source').value, 'MainCam');
  h.triggerBeforeUnload();
  assert.equal(ws3.closed, true);
});

test('Phase 2c ChatCanvas/pad: initial annotate preview runs after Hub GetInputList populates source', async () => {
  const h = createChatCanvasPadHarness({ search: '?mode=annotate' });
  await flushMicrotasks();

  assert.equal(MockHubWebSocket.instances.length, 1);
  const ws = MockHubWebSocket.instances[0];
  ws.triggerOpen();
  ws.emit('snapshot', { ok: true, state: 'connected', epoch: 1, seq: 1, last_error: null });
  await flushMicrotasks();

  assert.equal(h.els.get('status-pill').textContent, '接続完了');
  assert.equal(h.els.get('select-source').value, 'MainCam');
  assert.equal(h.screenshotCalls.length, 1);
  assert.equal(h.screenshotCalls[0].source_name, 'MainCam');
  assert.equal(h.els.get('annotate-bg-image').src, 'data:image/jpeg;base64,FAKEIMG');
  assert.equal(h.els.get('annotate-bg-image').hidden, false);
  h.triggerBeforeUnload();
});

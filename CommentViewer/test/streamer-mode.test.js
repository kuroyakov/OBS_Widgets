'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT_DIR = path.resolve(__dirname, '..');
const JS_DIR = path.join(ROOT_DIR, 'js');

class MockClassList {
  constructor(el) {
    this._el = el;
    this._set = new Set();
  }
  _syncFromString(str) {
    this._set = new Set(String(str || '').trim().split(/\s+/).filter(Boolean));
  }
  _toString() {
    return Array.from(this._set).join(' ');
  }
  add(...names) {
    for (const n of names) {
      if (n) this._set.add(String(n));
    }
  }
  remove(...names) {
    for (const n of names) {
      this._set.delete(String(n));
    }
  }
  contains(name) {
    return this._set.has(String(name));
  }
  toggle(name, force) {
    const key = String(name);
    if (force === true) {
      this._set.add(key);
      return true;
    }
    if (force === false) {
      this._set.delete(key);
      return false;
    }
    if (this._set.has(key)) {
      this._set.delete(key);
      return false;
    }
    this._set.add(key);
    return true;
  }
}

class MockElement {
  constructor(tagName = 'div') {
    this.tagName = String(tagName).toUpperCase();
    this.id = '';
    this.children = [];
    this.parentNode = null;
    this.style = {};
    this.dataset = {};
    this.attributes = {};
    this.listeners = new Map();
    this.textContent = '';
    this._innerHTML = '';
    this.hidden = false;
    this.disabled = false;
    this.checked = false;
    this.value = '';
    this.href = '';
    this.src = '';
    this.alt = '';
    this.title = '';
    this.type = '';
    this.scrollTop = 0;
    this.scrollHeight = 1000;
    this.clientHeight = 500;
    this.classList = new MockClassList(this);
  }

  get className() {
    return this.classList._toString();
  }
  set className(val) {
    this.classList._syncFromString(val);
  }
  get innerHTML() {
    return this._innerHTML;
  }
  set innerHTML(val) {
    this._innerHTML = String(val);
    if (val === '') {
      for (const c of this.children) c.parentNode = null;
      this.children = [];
    }
  }
  get firstChild() {
    return this.children[0] || null;
  }
  get firstElementChild() {
    return this.children[0] || null;
  }
  get nextSibling() {
    if (!this.parentNode) return null;
    const idx = this.parentNode.children.indexOf(this);
    return idx >= 0 ? (this.parentNode.children[idx + 1] || null) : null;
  }

  appendChild(child) {
    if (!child) return child;
    if (child.parentNode) {
      child.parentNode.removeChild(child);
    }
    child.parentNode = this;
    this.children.push(child);
    return child;
  }

  insertBefore(newNode, refNode) {
    if (!newNode) return newNode;
    if (newNode.parentNode) {
      newNode.parentNode.removeChild(newNode);
    }
    newNode.parentNode = this;
    if (!refNode) {
      this.children.push(newNode);
      return newNode;
    }
    const idx = this.children.indexOf(refNode);
    if (idx === -1) {
      this.children.push(newNode);
    } else {
      this.children.splice(idx, 0, newNode);
    }
    return newNode;
  }

  removeChild(child) {
    const idx = this.children.indexOf(child);
    if (idx !== -1) {
      this.children.splice(idx, 1);
      child.parentNode = null;
    }
    return child;
  }

  remove() {
    if (this.parentNode) {
      this.parentNode.removeChild(this);
    }
  }

  setAttribute(name, value) {
    this.attributes[name] = String(value);
    if (name === 'class') this.className = String(value);
    if (name === 'id') this.id = String(value);
  }

  getAttribute(name) {
    return Object.prototype.hasOwnProperty.call(this.attributes, name)
      ? this.attributes[name]
      : null;
  }

  addEventListener(type, fn) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(fn);
  }

  dispatchEvent(type, eventObj = {}) {
    const list = this.listeners.get(type) || [];
    for (const fn of list) {
      fn(Object.assign({ target: this, currentTarget: this }, eventObj));
    }
  }

  click() {
    if (this.disabled) return;
    this.dispatchEvent('click');
  }

  _matchesSelector(sel) {
    const s = sel.trim();
    if (s.startsWith('#')) return this.id === s.slice(1);
    if (s.startsWith('.')) {
      const classes = s.slice(1).split('.');
      return classes.every(c => this.classList.contains(c));
    }
    return this.tagName === s.toUpperCase();
  }

  querySelectorAll(selector) {
    const results = [];
    const walk = (node) => {
      for (const child of node.children) {
        if (child._matchesSelector(selector)) {
          results.push(child);
        }
        walk(child);
      }
    };
    walk(this);
    return results;
  }

  querySelector(selector) {
    return this.querySelectorAll(selector)[0] || null;
  }
}

function createMockDocument() {
  const body = new MockElement('body');
  const stage = new MockElement('div');
  stage.id = 'viewer-stage';
  body.appendChild(stage);

  const doc = {
    body,
    activeElement: null,
    createElement: (tag) => new MockElement(tag),
    createElementNS: (_ns, tag) => new MockElement(tag),
    querySelectorAll: (sel) => body.querySelectorAll(sel),
    querySelector: (sel) => body.querySelector(sel),
    getElementById(id) {
      const stack = [body];
      while (stack.length > 0) {
        const cur = stack.shift();
        if (cur.id === id) return cur;
        for (const c of cur.children) stack.push(c);
      }
      return null;
    }
  };
  return { doc, body, stage };
}

function createHarness({
  search = '',
  fetchImpl = null,
  obsSceneNames = {},
  obsCallImpl = null,
  autoConnectObs = false
} = {}) {
  const { doc, body, stage } = createMockDocument();

  const fetchCalls = [];
  const obsCalls = [];
  const audioCalls = [];
  const localStorageWrites = [];
  const broadcastChannelsCreated = [];
  const broadcastMessages = [];
  const intervals = [];
  const timeouts = [];
  const windowListeners = new Map();

  let obsCallbacks = null;
  const obsEventHandlers = new Map();
  const mockObsInstance = {
    on(ev, fn) {
      if (!obsEventHandlers.has(ev)) obsEventHandlers.set(ev, []);
      obsEventHandlers.get(ev).push(fn);
    },
    emit(ev, data) {
      for (const fn of (obsEventHandlers.get(ev) || [])) {
        fn(data);
      }
    },
    async call(method, params) {
      obsCalls.push({ method, params });
      if (typeof obsCallImpl === 'function') {
        return obsCallImpl(method, params);
      }
      return {};
    }
  };

  let obsConnected = false;

  const mockFetch = async (url, opts = {}) => {
    const method = (opts && opts.method) ? String(opts.method).toUpperCase() : 'GET';
    fetchCalls.push({ url: String(url), method, opts });
    if (typeof fetchImpl === 'function') {
      return fetchImpl(String(url), opts);
    }
    return {
      ok: true,
      status: 200,
      async json() { return {}; },
      async blob() { return {}; }
    };
  };

  class MockBroadcastChannel {
    constructor(name) {
      this.name = name;
      this.onmessage = null;
      broadcastChannelsCreated.push(name);
    }
    postMessage(msg) {
      broadcastMessages.push({ channel: this.name, msg });
    }
    close() {}
  }

  class MockAudio {
    constructor(src) {
      audioCalls.push(src);
      this.src = src;
    }
    play() { return Promise.resolve(); }
    pause() {}
    removeAttribute() {}
    load() {}
  }

  class MockWebSocket {
    constructor(url) {
      this.url = url;
      this.readyState = 1;
    }
    send() {}
    close() {}
  }
  MockWebSocket.OPEN = 1;

  const localStorageStore = new Map();
  const localStorage = {
    getItem(k) { return localStorageStore.has(k) ? localStorageStore.get(k) : null; },
    setItem(k, v) {
      localStorageWrites.push({ key: k, value: v });
      localStorageStore.set(k, String(v));
    }
  };

  const trackedSetInterval = (fn, ms) => {
    const handle = { id: intervals.length + 1, fn, ms, cleared: false };
    intervals.push(handle);
    return handle;
  };
  const trackedClearInterval = (handle) => {
    if (handle && typeof handle === 'object') handle.cleared = true;
  };
  const trackedSetTimeout = (fn, ms) => {
    const handle = { id: timeouts.length + 1, fn, ms, cleared: false };
    timeouts.push(handle);
    return handle;
  };
  const trackedClearTimeout = (handle) => {
    if (handle && typeof handle === 'object') handle.cleared = true;
  };

  const sandbox = {
    console: { log() {}, info() {}, warn() {}, error() {} },
    URLSearchParams,
    AbortController,
    AbortSignal,
    Date,
    Math,
    Number,
    String,
    Boolean,
    Array,
    Object,
    Map,
    Set,
    WeakSet,
    Promise,
    JSON,
    RegExp,
    Error,
    parseInt,
    isNaN,
    encodeURIComponent,
    URL: {
      createObjectURL: () => 'blob:mock',
      revokeObjectURL: () => {}
    },
    document: doc,
    localStorage,
    BroadcastChannel: MockBroadcastChannel,
    Audio: MockAudio,
    WebSocket: MockWebSocket,
    fetch: mockFetch,
    authFetch: mockFetch,
    setInterval: trackedSetInterval,
    clearInterval: trackedClearInterval,
    setTimeout: trackedSetTimeout,
    clearTimeout: trackedClearTimeout,
    initViewer: () => {}
  };

  sandbox.window = sandbox;
  sandbox.location = {
    protocol: 'http:',
    host: 'localhost:8080',
    hostname: 'localhost',
    search
  };
  sandbox.addEventListener = (type, fn) => {
    if (!windowListeners.has(type)) windowListeners.set(type, []);
    windowListeners.get(type).push(fn);
  };
  sandbox.OBS_LOCAL_ENV = {
    TWITCH_CHANNEL: 'testchannel',
    OBS_SCENE_NAMES: Object.assign({}, obsSceneNames)
  };
  sandbox.OBSWidgetsEnv = {
    API_BASE: '',
    OBS_SCENE_NAMES: Object.assign({
      starting: 'Starting',
      liveMain: 'Live Main',
      liveChat: 'Live Chat',
      ending: 'Ending',
      intermission: ''
    }, obsSceneNames),
    configReady: Promise.resolve(null)
  };
  let hubCallbacks = null;
  const mockHubClient = {
    connect() {
      if (autoConnectObs) {
        obsConnected = true;
        if (hubCallbacks && hubCallbacks.onSnapshot) {
          hubCallbacks.onSnapshot({
            ok: true,
            state: 'connected',
            epoch: 1,
            seq: 1,
            current_program_scene: 'Live Main',
            scenes: ['Live Main', 'Intermission'],
            stream: { active: false, duration_ms: 0 },
            last_error: null,
          });
        }
      }
    },
    disconnect() {
      obsConnected = false;
    },
    getUiState() {
      return { hubConnected: obsConnected, transportConnected: obsConnected, hubState: obsConnected ? 'connected' : 'disconnected' };
    },
    async sendCommand(method, params) {
      if (!obsConnected) return { ok: false, error: { message: 'not connected' } };
      const data = await mockObsInstance.call(method, params);
      return { ok: true, epoch: 1, data: data || {} };
    },
    get connected() { return obsConnected; },
    get sseConnected() { return obsConnected; },
    get transportConnected() { return obsConnected; },
  };
  sandbox.OBSWidgetsHubClient = {
    createObsHubClient(opts) {
      hubCallbacks = opts;
      return mockHubClient;
    },
  };
  const origEmit = mockObsInstance.emit.bind(mockObsInstance);
  mockObsInstance.emit = (event, data) => {
    origEmit(event, data);
    if (!hubCallbacks) return;
    if (event === 'StreamStateChanged' && hubCallbacks.onStreamStateChanged) {
      hubCallbacks.onStreamStateChanged({ active: Boolean(data && data.outputActive) });
    } else if (event === 'CurrentProgramSceneChanged' && hubCallbacks.onSceneChanged) {
      hubCallbacks.onSceneChanged({ scene_name: data && data.sceneName });
    } else if (event === 'SceneListChanged' && hubCallbacks.onSceneListChanged) {
      hubCallbacks.onSceneListChanged({ scenes: (data && data.scenes) || [] });
    }
  };
  sandbox.OBSWidgetsClient = {
    createManagedObsClient(opts) {
      obsCallbacks = opts;
      return {
        connect() {
          if (autoConnectObs) {
            obsConnected = true;
            if (opts.setupListeners) opts.setupListeners(mockObsInstance);
            if (opts.onConnected) opts.onConnected(mockObsInstance);
          }
        },
        async call(method, params) {
          if (!obsConnected) return null;
          return mockObsInstance.call(method, params);
        },
        get connected() { return obsConnected; },
        get instance() { return obsConnected ? mockObsInstance : null; }
      };
    }
  };

  const ctx = vm.createContext(sandbox);

  function loadScripts(names) {
    for (const name of names) {
      const code = fs.readFileSync(path.join(JS_DIR, name), 'utf8');
      vm.runInContext(code, ctx, { filename: name });
    }
  }

  return {
    ctx,
    doc,
    body,
    stage,
    fetchCalls,
    obsCalls,
    audioCalls,
    localStorageWrites,
    broadcastChannelsCreated,
    broadcastMessages,
    intervals,
    timeouts,
    windowListeners,
    mockObsInstance,
    triggerObsConnect() {
      obsConnected = true;
      if (hubCallbacks && hubCallbacks.onSnapshot) {
        hubCallbacks.onSnapshot({
          ok: true,
          state: 'connected',
          epoch: 1,
          seq: 1,
          current_program_scene: 'Live Main',
          scenes: ['Live Main', 'Intermission'],
          stream: { active: true, duration_ms: 65000 },
          last_error: null,
        });
      }
      if (obsCallbacks && obsCallbacks.setupListeners) obsCallbacks.setupListeners(mockObsInstance);
      if (obsCallbacks && obsCallbacks.onConnected) obsCallbacks.onConnected(mockObsInstance);
    },
    triggerObsDisconnect() {
      obsConnected = false;
      if (hubCallbacks && hubCallbacks.onStateChange) hubCallbacks.onStateChange('disconnected', { snapshot: false });
      if (obsCallbacks && obsCallbacks.onDisconnected) obsCallbacks.onDisconnected();
    },
    loadScripts
  };
}

const ALL_VIEWER_SCRIPTS = [
  'state-settings.js',
  'feed-logger.js',
  'translator-jimaku.js',
  'voicevox-tts.js',
  'feed-renderer.js',
  'twitch-client.js',
  'youtube-poller.js',
  'streamer-mode.js'
];

test('VIEWER_MODE URL parameter parsing handles all boundary inputs', () => {
  const cases = [
    { search: '', expected: false },
    { search: '?theme=comic&hud=0', expected: false },
    { search: '?mode=', expected: false },
    { search: '?mode=foo', expected: false },
    { search: '?mode=streamer', expected: true },
    { search: '?mode=STREAMER', expected: true },
    { search: '?mode=%20StReAmEr%20', expected: true }
  ];

  for (const c of cases) {
    const h = createHarness({ search: c.search });
    h.loadScripts(['state-settings.js']);
    assert.equal(h.ctx.VIEWER_MODE.isStreamer, c.expected, `search=${c.search}`);
    assert.equal(Object.isFrozen(h.ctx.VIEWER_MODE), true);
    assert.equal(h.body.classList.contains('mode-streamer'), c.expected, `body class for ${c.search}`);
    if (c.expected) {
      assert.equal(h.ctx.VIEWER_MODE.maxComments, 300);
      assert.equal(h.ctx.VIEWER_MODE.allowTts, false);
      assert.equal(h.ctx.VIEWER_MODE.allowFeedLog, false);
      assert.equal(h.ctx.VIEWER_MODE.allowJimakuSync, false);
      assert.equal(h.ctx.VIEWER_MODE.allowChromeTranslateBridge, false);
      assert.equal(h.ctx.VIEWER_MODE.allowBrowserDirectTranslate, false);
      assert.equal(h.ctx.VIEWER_MODE.allowRemoteSettingsWrite, false);
      assert.equal(h.ctx.VIEWER_MODE.allowBroadcastChannelSync, false);
      assert.equal(h.ctx.VIEWER_MODE.allowStatusReport, false);
      assert.equal(h.ctx.VIEWER_MODE.allowRemoteCommands, false);
      assert.equal(h.ctx.VIEWER_MODE.allowUserLedger, false);
      assert.equal(h.ctx.VIEWER_MODE.allowAutoHide, false);
    } else {
      assert.equal(h.ctx.VIEWER_MODE.maxComments, null);
      assert.equal(h.ctx.VIEWER_MODE.allowTts, true);
      assert.equal(h.ctx.VIEWER_MODE.allowFeedLog, true);
      assert.equal(h.ctx.VIEWER_MODE.allowStatusReport, true);
      assert.equal(h.ctx.VIEWER_MODE.allowRemoteCommands, true);
      assert.equal(h.ctx.VIEWER_MODE.allowUserLedger, true);
    }
  }
});

test('?mode=streamer suppresses all forbidden side-effect endpoints, OBS broadcasts, Audio, localStorage, and BroadcastChannel', async () => {
  const h = createHarness({
    search: '?mode=streamer',
    autoConnectObs: true,
    fetchImpl: async (url, opts) => {
      if (url.endsWith('/api/translate')) {
        return {
          ok: true,
          status: 200,
          async json() {
            return { translated_text: 'こんにちは世界', detected_lang: 'en' };
          }
        };
      }
      if (url.endsWith('/api/comment-viewer/status') && (!opts.method || opts.method === 'GET')) {
        return {
          ok: true,
          status: 200,
          async json() {
            return {
              viewer_settings_seq: 1,
              users_seq: 5,
              commands: [{ seq: 1, type: 'clear_feed' }]
            };
          }
        };
      }
      if (url.endsWith('/api/away-state')) {
        return { ok: true, status: 200, async json() { return { active: false }; } };
      }
      if (url.endsWith('/api/launcher/status')) {
        return { ok: false, status: 404, async json() { return { error: 'Not Found' }; } };
      }
      if (url.includes('/api/youtube/poll')) {
        return { ok: true, status: 200, async json() { return { status: 'live', latest_seq: 1, events: [] }; } };
      }
      return { ok: true, status: 200, async json() { return {}; } };
    }
  });

  h.loadScripts(ALL_VIEWER_SCRIPTS);

  // Trigger Japanese chat, foreign chat, alert, settings write, status report, TTS, FeedLog, remote command sync
  await h.ctx.handleIncomingChat({
    platform: 'twitch',
    messageId: 'msg-jp-1',
    userLogin: 'alice',
    userName: 'Alice',
    badges: [{ label: 'MOD', cls: 'badge-mod' }],
    fragments: [{ type: 'text', text: 'こんにちは！' }],
    rawText: 'こんにちは！'
  });

  await h.ctx.handleIncomingChat({
    platform: 'twitch',
    messageId: 'msg-en-1',
    userLogin: 'bob',
    userName: 'Bob',
    fragments: [{ type: 'text', text: 'This game looks super fun!' }],
    rawText: 'This game looks super fun!'
  });

  await h.ctx.handleIncomingAlert({
    platform: 'twitch',
    alertId: 'alert-1',
    kind: 'cheer',
    typeLabel: '100 BITS',
    titleText: 'Bob cheered 100 bits',
    userInput: 'Keep it up!',
    userName: 'Bob',
    userLogin: 'bob'
  });

  h.ctx.applySettingsToUI({ tts_enabled: true, hide_after_sec: 5 }, true);
  h.ctx.reportViewerStatusToServer();
  await h.ctx.loadVoicevoxSpeakers();
  h.ctx.enqueueTts('テスト読み上げ');
  h.ctx.notifyTtsState(true);
  await h.ctx.notifyForeignCommentToJimakuChan('en');
  await h.ctx.syncSettingsFromServerIfChanged();
  await h.ctx.syncSettingsFromServerIfChanged();
  h.ctx.handleEventSubNotification('stream.online', { started_at: '2026-12-09T00:00:00Z' });
  h.ctx.handleEventSubNotification('stream.offline', {});
  h.ctx.handleEventSubNotification('channel.hype_train.begin', { id: 'ht1', level: 1, total: 100, goal: 500, progress: 100 });

  const forbiddenChecks = [
    (c) => c.url.includes('/api/feed-log'),
    (c) => c.url.includes('/api/subtitle/lang'),
    (c) => c.url.includes('/api/voicevox/'),
    (c) => c.url.includes('127.0.0.1:50021'),
    (c) => c.url.includes('/api/twitch/save-config'),
    (c) => c.url.includes('/api/comment-viewer/status') && c.method === 'POST',
    (c) => c.url.includes('/api/comment-viewer/users/visit'),
    (c) => c.url.includes('/api/comment-viewer/users'),
    (c) => c.url.includes('/api/tts/state'),
    (c) => c.url.includes('translate.googleapis.com'),
    (c) => c.url.includes('mymemory.translated.net')
  ];

  for (const check of forbiddenChecks) {
    const matched = h.fetchCalls.filter(check);
    assert.equal(matched.length, 0, `Forbidden fetch occurred: ${JSON.stringify(matched)}`);
  }

  // Server translate WAS used for foreign comment
  assert.ok(h.fetchCalls.some(c => c.url.endsWith('/api/translate') && c.method === 'POST'));

  // Translated card includes original text alongside Japanese translation
  const foreignCard = h.stage.querySelectorAll('.comment-card').find(el => el.dataset.messageId === 'msg-en-1');
  assert.ok(foreignCard);
  const origEl = foreignCard.querySelector('.comment-original');
  assert.ok(origEl);
  assert.equal(origEl.textContent, 'This game looks super fun!');

  // Zero BroadcastCustomEvent, zero Audio, zero localStorage writes, zero control BroadcastChannel
  assert.equal(h.obsCalls.filter(c => c.method === 'BroadcastCustomEvent').length, 0);
  assert.equal(h.audioCalls.length, 0);
  assert.equal(h.localStorageWrites.length, 0);
  assert.equal(h.broadcastChannelsCreated.includes('obs_widgets_comment_viewer_v1'), false);
  assert.equal(h.broadcastMessages.length, 0);
  // pagehide TTS unload listener not registered; beforeunload includes StreamerMode.destroy (and shared Hub cleanup)
  assert.equal((h.windowListeners.get('pagehide') || []).length, 0);
  const unloadListeners = h.windowListeners.get('beforeunload') || [];
  assert.equal(unloadListeners.includes(h.ctx.StreamerMode.destroy), true);
  assert.equal(unloadListeners.length, 2);
  // clear_feed remote command did NOT clear streamer timeline
  assert.ok(h.stage.querySelectorAll('.feed-item').length >= 3);

  h.ctx.StreamerMode.destroy();
});

test('Normal mode (?mode unspecified) preserves FeedLog, TTS, jimaku sync, max_comments cap, and does not activate StreamerMode', async () => {
  const h = createHarness({
    search: '',
    autoConnectObs: true,
    fetchImpl: async (url) => {
      if (url.includes('/api/feed-log/status')) {
        return { ok: true, status: 200, async json() { return { session_open: true }; } };
      }
      return { ok: true, status: 200, async json() { return {}; } };
    }
  });

  h.loadScripts(ALL_VIEWER_SCRIPTS);

  assert.equal(h.ctx.VIEWER_MODE.isStreamer, false);
  assert.equal(h.ctx.StreamerMode, undefined);
  assert.equal(h.doc.getElementById('streamer-header'), null);
  assert.equal(h.broadcastChannelsCreated.includes('obs_widgets_comment_viewer_v1'), true);

  for (let i = 0; i < 12; i++) {
    await h.ctx.handleIncomingChat({
      platform: 'twitch',
      messageId: `norm-${i}`,
      userLogin: 'u1',
      userName: 'User1',
      fragments: [{ type: 'text', text: `メッセージ ${i}` }],
      rawText: `メッセージ ${i}`
    });
  }
  assert.equal(h.stage.children.length, 8);
  assert.ok(h.fetchCalls.some(c => c.url.includes('/api/feed-log') && c.method === 'POST'));
  assert.ok(h.fetchCalls.some(c => c.url.includes('/api/tts/state') && c.method === 'POST'));

  await h.ctx.notifyForeignCommentToJimakuChan('en');
  assert.ok(h.fetchCalls.some(c => c.url.includes('/api/subtitle/lang') && c.method === 'POST'));
  assert.ok(h.obsCalls.some(c => c.method === 'BroadcastCustomEvent'));
});

test('Timeline: 300-item retention, auto-follow pause/unread/resume, single read marker, filter, CLEARMSG/CLEARCHAT, system events', async () => {
  const h = createHarness({
    search: '?mode=streamer',
    fetchImpl: async (url) => {
      if (url.endsWith('/api/away-state') || url.endsWith('/api/launcher/status')) {
        return { ok: false, status: 404, async json() { return {}; } };
      }
      return { ok: true, status: 200, async json() { return { status: 'live', latest_seq: 1, events: [] }; } };
    }
  });

  h.loadScripts(ALL_VIEWER_SCRIPTS);

  // 305 comments -> capped at 300
  for (let i = 0; i < 305; i++) {
    await h.ctx.handleIncomingChat({
      platform: 'twitch',
      messageId: `m-${i}`,
      userLogin: i % 2 === 0 ? 'alice' : 'bob',
      userName: i % 2 === 0 ? 'Alice' : 'Bob',
      fragments: [{ type: 'text', text: `テスト ${i}` }],
      rawText: `テスト ${i}`
    });
  }
  assert.equal(h.stage.querySelectorAll('.feed-item').length, 300);

  // Scroll up pauses auto-follow and counts unread
  h.stage.scrollHeight = 2000;
  h.stage.clientHeight = 500;
  h.stage.scrollTop = 400; // dist = 1100 > 40
  h.stage.dispatchEvent('scroll');
  assert.equal(h.ctx.StreamerMode.getState().isFollowing, false);

  await h.ctx.handleIncomingChat({
    platform: 'youtube',
    messageId: 'm-unread-1',
    userLogin: 'carol',
    userName: 'Carol',
    fragments: [{ type: 'text', text: '未読メッセージ' }],
    rawText: '未読メッセージ'
  });
  const scrollBtn = h.doc.getElementById('sm-scroll-latest');
  assert.equal(scrollBtn.hidden, false);
  assert.match(scrollBtn.textContent, /未読 1 件/);

  scrollBtn.click();
  assert.equal(h.ctx.StreamerMode.getState().isFollowing, true);
  assert.equal(h.ctx.StreamerMode.getState().unreadCount, 0);
  assert.equal(scrollBtn.hidden, true);

  // Read marker: single marker moves on second tap
  const btnReadMarker = h.doc.getElementById('sm-btn-read-marker');
  btnReadMarker.click();
  assert.equal(h.stage.querySelectorAll('.read-marker').length, 1);
  await h.ctx.handleIncomingChat({
    platform: 'twitch',
    messageId: 'm-after-read',
    userLogin: 'alice',
    userName: 'Alice',
    fragments: [{ type: 'text', text: '既読後のコメント' }],
    rawText: '既読後のコメント'
  });
  btnReadMarker.click();
  assert.equal(h.stage.querySelectorAll('.read-marker').length, 1);
  assert.equal(h.stage.children[h.stage.children.length - 1].classList.contains('read-marker'), true);

  // Filter toggle
  const btnEvents = h.doc.getElementById('sm-filter-events');
  const btnAll = h.doc.getElementById('sm-filter-all');
  btnEvents.click();
  assert.equal(h.stage.classList.contains('filter-events-only'), true);
  assert.equal(btnEvents.getAttribute('aria-pressed'), 'true');
  btnAll.click();
  assert.equal(h.stage.classList.contains('filter-events-only'), false);
  assert.equal(btnAll.getAttribute('aria-pressed'), 'true');

  // CLEARMSG marks matching card with .is-deleted + [削除済] without removing it
  h.ctx.processRawIrcData('@target-msg-id=m-after-read;login=alice :tmi.twitch.tv CLEARMSG #testchannel :deleted');
  const deletedCard = h.stage.querySelectorAll('.comment-card').find(c => c.dataset.messageId === 'm-after-read');
  assert.ok(deletedCard);
  assert.equal(deletedCard.classList.contains('is-deleted'), true);
  assert.ok(deletedCard.querySelector('.deleted-tag'));

  // CLEARCHAT for user marks user's cards; CLEARCHAT all appends system event
  h.ctx.processRawIrcData('@tmi-sent-ts=123 :tmi.twitch.tv CLEARCHAT #testchannel :carol');
  const carolCard = h.stage.querySelectorAll('.comment-card').find(c => c.dataset.userLogin === 'carol');
  assert.ok(carolCard);
  assert.equal(carolCard.classList.contains('is-deleted'), true);

  const beforeSysCount = h.stage.querySelectorAll('.system-event-card').length;
  h.ctx.processRawIrcData('@tmi-sent-ts=124 :tmi.twitch.tv CLEARCHAT #testchannel');
  h.ctx.handleEventSubNotification('stream.online', { started_at: '2026-12-09T00:00:00Z' });
  h.ctx.handleEventSubNotification('stream.offline', {});
  h.ctx.handleEventSubNotification('channel.hype_train.progress', { id: 'ht2', level: 2, total: 500, goal: 1000, progress: 500 });
  assert.equal(h.stage.querySelectorAll('.system-event-card').length, beforeSysCount + 4);

  h.ctx.StreamerMode.destroy();
});

test('404 degradation hides away UI + stops polling and hides Controller link; 500 shows server banner and keeps polling', async () => {
  // Case A: 404 on both /api/away-state and /api/launcher/status
  const h404 = createHarness({
    search: '?mode=streamer',
    fetchImpl: async (url) => {
      if (url.endsWith('/api/away-state') || url.endsWith('/api/launcher/status')) {
        return { ok: false, status: 404, async json() { return { error: 'Not Found' }; } };
      }
      return { ok: true, status: 200, async json() { return { status: 'live', latest_seq: 1, events: [] }; } };
    }
  });
  h404.loadScripts(ALL_VIEWER_SCRIPTS);
  await new Promise(r => setImmediate(r));

  assert.equal(h404.doc.getElementById('sm-away-section').hidden, true);
  assert.equal(h404.doc.getElementById('sm-link-controller').hidden, true);
  assert.equal(h404.doc.getElementById('sm-server-banner').hidden, true);
  assert.equal(h404.ctx.StreamerMode.getState().awayPollTimer, null);
  h404.ctx.StreamerMode.destroy();

  // Case B: 200 on /api/launcher/status shows Controller link; 500 on /api/away-state shows banner & keeps polling
  const h500 = createHarness({
    search: '?mode=streamer',
    fetchImpl: async (url) => {
      if (url.endsWith('/api/launcher/status')) {
        return { ok: true, status: 200, async json() { return { ok: true }; } };
      }
      if (url.endsWith('/api/away-state')) {
        return { ok: false, status: 500, async json() { return { error: 'Internal Server Error' }; } };
      }
      return { ok: true, status: 200, async json() { return { status: 'live', latest_seq: 1, events: [] }; } };
    }
  });
  h500.loadScripts(ALL_VIEWER_SCRIPTS);
  await new Promise(r => setImmediate(r));

  assert.equal(h500.doc.getElementById('sm-link-controller').hidden, false);
  assert.equal(h500.doc.getElementById('sm-away-section').hidden, false);
  assert.equal(h500.doc.getElementById('sm-server-banner').hidden, false);
  assert.notEqual(h500.ctx.StreamerMode.getState().awayPollTimer, null);
  h500.ctx.StreamerMode.destroy();
});

test('Emergency operations require 2-step confirmation, stop vertical before StopStream, and disable on OBS disconnect', async () => {
  const h = createHarness({
    search: '?mode=streamer',
    obsSceneNames: { intermission: 'Intermission' },
    obsCallImpl: async (method) => {
      if (method === 'GetStreamStatus') {
        return { outputActive: true, outputDuration: 65000, outputTotalFrames: 1000, outputSkippedFrames: 0, outputCongestion: 0 };
      }
      if (method === 'GetCurrentProgramScene') {
        return { currentProgramSceneName: 'Live Main' };
      }
      if (method === 'GetSceneList') {
        return { scenes: [{ sceneName: 'Live Main' }, { sceneName: 'Intermission' }] };
      }
      if (method === 'GetOutputList') {
        return {
          outputs: [
            { outputName: 'adv_stream', outputKind: 'rtmp_output', outputActive: true, outputFlags: { OBS_OUTPUT_SERVICE: true } },
            { outputName: 'aitum_vertical_rtmp', outputKind: 'rtmp_output', outputActive: true, outputFlags: { OBS_OUTPUT_SERVICE: true } }
          ]
        };
      }
      if (method === 'GetStats') {
        return { outputTotalFrames: 1000, outputSkippedFrames: 0 };
      }
      return {};
    },
    fetchImpl: async (url) => {
      if (url.endsWith('/api/away-state')) {
        return { ok: true, status: 200, async json() { return { active: false }; } };
      }
      return { ok: true, status: 200, async json() { return { status: 'live', latest_seq: 1, events: [] }; } };
    }
  });

  h.loadScripts(ALL_VIEWER_SCRIPTS);

  // Before OBS connect: header shows -- and buttons disabled
  assert.equal(h.doc.getElementById('sm-live-badge').textContent, '--');
  assert.equal(h.doc.getElementById('sm-btn-intermission').disabled, true);
  assert.equal(h.doc.getElementById('sm-btn-stop-stream').disabled, true);

  // Connect OBS
  h.triggerObsConnect();
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));

  assert.equal(h.doc.getElementById('sm-live-badge').textContent, 'ON AIR');
  assert.equal(h.doc.getElementById('sm-scene').textContent, 'Scene: Live Main');
  assert.equal(h.doc.getElementById('sm-vertical').textContent, '縦: ON');
  assert.equal(h.doc.getElementById('sm-btn-intermission').disabled, false);
  assert.equal(h.doc.getElementById('sm-btn-stop-stream').disabled, false);

  // Intermission 2-step confirmation: 1st tap does NOT call SetCurrentProgramScene
  const btnIntermission = h.doc.getElementById('sm-btn-intermission');
  btnIntermission.click();
  assert.equal(h.obsCalls.filter(c => c.method === 'SetCurrentProgramScene').length, 0);
  // 2nd tap within 3s calls SetCurrentProgramScene
  btnIntermission.click();
  await new Promise(r => setImmediate(r));
  const sceneCalls = h.obsCalls.filter(c => c.method === 'SetCurrentProgramScene');
  assert.equal(sceneCalls.length, 1);
  assert.equal(sceneCalls[0].params.sceneName, 'Intermission');

  // Emergency stop modal: checkbox required before StopStream executes
  h.obsCalls.length = 0;
  const btnStop = h.doc.getElementById('sm-btn-stop-stream');
  const modal = h.doc.getElementById('sm-stop-modal');
  const chk = h.doc.getElementById('sm-stop-confirm-chk');
  const btnExec = h.doc.getElementById('sm-stop-confirm-exec');

  btnStop.click();
  assert.equal(modal.hidden, false);
  assert.equal(btnExec.disabled, true);
  btnExec.click(); // disabled -> no-op
  assert.equal(h.obsCalls.length, 0);

  chk.checked = true;
  chk.dispatchEvent('change');
  assert.equal(btnExec.disabled, false);
  btnExec.click();
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));

  const stopOrder = h.obsCalls
    .map(c => c.method)
    .filter(m => m === 'GetOutputList' || m === 'StopOutput' || m === 'StopStream');
  assert.deepEqual(stopOrder.slice(0, 3), ['GetOutputList', 'StopOutput', 'StopStream']);

  // Disconnect OBS resets header to -- and disables buttons
  h.triggerObsDisconnect();
  assert.equal(h.doc.getElementById('sm-live-badge').textContent, '--');
  assert.equal(h.doc.getElementById('sm-scene').textContent, 'Scene: --');
  assert.equal(h.doc.getElementById('sm-vertical').textContent, '縦: --');
  assert.equal(h.doc.getElementById('sm-btn-intermission').disabled, true);
  assert.equal(h.doc.getElementById('sm-btn-stop-stream').disabled, true);

  h.ctx.StreamerMode.destroy();
});

test('Non-stream outputs (aitum_vertical_record, vertical_backtrack, virtualcam) do not set verticalActive and are not passed to StopOutput', async () => {
  let mainStreaming = false;
  const h = createHarness({
    search: '?mode=streamer',
    obsCallImpl: async (method) => {
      if (method === 'GetStreamStatus') {
        return { outputActive: mainStreaming, outputDuration: 10000, outputTotalFrames: 100, outputSkippedFrames: 0, outputCongestion: 0 };
      }
      if (method === 'GetCurrentProgramScene') {
        return { currentProgramSceneName: 'Live Main' };
      }
      if (method === 'GetSceneList') {
        return { scenes: [{ sceneName: 'Live Main' }] };
      }
      if (method === 'GetOutputList') {
        return {
          outputs: [
            { outputName: 'adv_stream', outputKind: 'rtmp_output', outputActive: mainStreaming, outputFlags: { OBS_OUTPUT_SERVICE: true } },
            { outputName: 'aitum_vertical_record', outputKind: 'ffmpeg_muxer', outputActive: true, outputFlags: { OBS_OUTPUT_SERVICE: false } },
            { outputName: 'vertical_backtrack', outputKind: 'replay_buffer', outputActive: true, outputFlags: { OBS_OUTPUT_SERVICE: false } },
            { outputName: 'virtualcam_output', outputKind: 'virtualcam_output', outputActive: true, outputFlags: { OBS_OUTPUT_SERVICE: true } }
          ]
        };
      }
      if (method === 'GetStats') {
        return { outputTotalFrames: 100, outputSkippedFrames: 0 };
      }
      return {};
    },
    fetchImpl: async (url) => {
      if (url.endsWith('/api/away-state') || url.endsWith('/api/launcher/status')) {
        return { ok: false, status: 404, async json() { return {}; } };
      }
      return { ok: true, status: 200, async json() { return { status: 'live', latest_seq: 1, events: [] }; } };
    }
  });

  h.loadScripts(ALL_VIEWER_SCRIPTS);
  h.triggerObsConnect();
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));

  // Only non-stream outputs are active while main stream is offline -> verticalActive must stay false
  assert.equal(h.ctx.StreamerMode.getState().verticalActive, false);
  assert.equal(h.doc.getElementById('sm-vertical').textContent, '縦: OFF');
  assert.equal(h.doc.getElementById('sm-btn-stop-stream').disabled, true);

  // Now main stream goes live; emergency stop must call StopStream but NEVER StopOutput for non-stream outputs
  mainStreaming = true;
  h.mockObsInstance.emit('StreamStateChanged', { outputActive: true });
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));

  assert.equal(h.ctx.StreamerMode.getState().verticalActive, false);
  assert.equal(h.doc.getElementById('sm-btn-stop-stream').disabled, false);

  h.obsCalls.length = 0;
  h.doc.getElementById('sm-btn-stop-stream').click();
  const chk = h.doc.getElementById('sm-stop-confirm-chk');
  chk.checked = true;
  chk.dispatchEvent('change');
  h.doc.getElementById('sm-stop-confirm-exec').click();
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));

  const stopOutputCalls = h.obsCalls.filter(c => c.method === 'StopOutput');
  assert.equal(stopOutputCalls.length, 0);
  const stopStreamCalls = h.obsCalls.filter(c => c.method === 'StopStream');
  assert.equal(stopStreamCalls.length, 1);

  h.ctx.StreamerMode.destroy();
});

// ========================================================
// Phase 2a: Hub 移行・共有クライアント遮断・ST-2/ST-3・切り戻し検証
// ========================================================
const HUB_CLIENT_CODE_FOR_SM = fs.readFileSync(
  path.resolve(__dirname, '..', '..', 'shared', 'obs-hub-client.js'),
  'utf8'
);

class MockHubEventSource {
  constructor(url) {
    this.url = url;
    this.closed = false;
    this.listeners = new Map();
    this.onopen = null;
    this.onerror = null;
    MockHubEventSource.instances.push(this);
  }
  addEventListener(type, fn) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(fn);
  }
  emit(type, payload) {
    const ev = { data: typeof payload === 'string' ? payload : JSON.stringify(payload) };
    for (const fn of (this.listeners.get(type) || [])) fn(ev);
  }
  triggerOpen() {
    if (typeof this.onopen === 'function') this.onopen();
  }
  close() {
    this.closed = true;
  }
}
MockHubEventSource.instances = [];

class MockHubWebSocket {
  constructor(url) {
    this.url = String(url);
    this.readyState = 0;
    this.closed = false;
    this.sent = [];
    this.onopen = null;
    this.onmessage = null;
    this.onerror = null;
    this.onclose = null;
    if (this.url.includes('/api/obs/hub/ws')) {
      MockHubWebSocket.instances.push(this);
    }
  }
  send(data) {
    this.sent.push(data);
  }
  emit(type, payload) {
    const ev = { data: JSON.stringify({ event: type, data: payload }) };
    if (typeof this.onmessage === 'function') this.onmessage(ev);
  }
  triggerOpen() {
    this.readyState = 1;
    if (typeof this.onopen === 'function') this.onopen();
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
MockHubWebSocket.instances = [];

function createHubStreamerHarness({
  search = '?mode=streamer',
  configReadyData = {},
  commandHandler = null,
  useFetchSse = false,
  sseStatus = 200,
} = {}) {
  MockHubEventSource.instances = [];
  MockHubWebSocket.instances = [];
  const { doc, body, stage } = createMockDocument();
  const cmdCalls = [];
  const sharedObsCalls = [];
  const intervals = [];
  let sharedObsCallbacks = null;
  let sharedObsConnected = false;

  const sharedObsInstance = {
    on() {},
    emit() {},
    async call(method, params) {
      sharedObsCalls.push({ method, params });
      return {};
    },
  };

  const mockFetch = async (url, opts = {}) => {
    const u = String(url);
    if (useFetchSse && u.startsWith('/api/obs/hub/stream')) {
      return { ok: sseStatus >= 200 && sseStatus < 300, status: sseStatus, headers: { get: () => null } };
    }
    if (u === '/api/obs/hub/command') {
      const parsed = JSON.parse(opts.body || '{}');
      cmdCalls.push(parsed);
      if (typeof commandHandler === 'function') {
        return commandHandler(parsed);
      }
      if (parsed.request_type === 'GetStreamStatus') {
        return { ok: true, status: 200, async json() { return { ok: true, epoch: 1, data: { outputActive: true, outputDuration: 5000, outputTotalFrames: 100, outputSkippedFrames: 0, outputCongestion: 0 } }; } };
      }
      if (parsed.request_type === 'GetOutputList') {
        return {
          ok: true,
          status: 200,
          async json() {
            return {
              ok: true,
              epoch: 1,
              data: {
                outputs: [
                  { outputName: 'adv_stream', outputKind: 'rtmp_output', outputActive: true, outputFlags: { OBS_OUTPUT_SERVICE: true } },
                  { outputName: 'vertical_stream', outputKind: 'rtmp_output', outputActive: true, outputFlags: { OBS_OUTPUT_SERVICE: true } },
                ],
              },
            };
          },
        };
      }
      if (parsed.request_type === 'GetStats') {
        return { ok: true, status: 200, async json() { return { ok: true, epoch: 1, data: { outputTotalFrames: 100, outputSkippedFrames: 0 } }; } };
      }
      return { ok: true, status: 200, async json() { return { ok: true, epoch: 1, data: {} }; } };
    }
    if (u.endsWith('/api/away-state') || u.endsWith('/api/launcher/status')) {
      return { ok: false, status: 404, async json() { return {}; } };
    }
    return { ok: true, status: 200, async json() { return { status: 'live', latest_seq: 1, events: [] }; } };
  };

  const sandbox = {
    console: { log() {}, info() {}, warn() {}, error() {} },
    URLSearchParams,
    AbortController: globalThis.AbortController,
    AbortSignal: globalThis.AbortSignal,
    Date, Math, Number, String, Boolean, Array, Object, Map, Set, WeakSet, Promise, JSON, RegExp, Error, parseInt, isNaN, encodeURIComponent,
    URL: { createObjectURL: () => 'blob:mock', revokeObjectURL: () => {} },
    document: doc,
    localStorage: { getItem: () => null, setItem() {} },
    BroadcastChannel: class { constructor() {} postMessage() {} close() {} },
    Audio: class { play() { return Promise.resolve(); } pause() {} removeAttribute() {} load() {} },
    WebSocket: MockHubWebSocket,
    fetch: mockFetch,
    authFetch: mockFetch,
    EventSource: MockHubEventSource,
    setInterval: (fn, ms) => { const h = { fn, ms, cleared: false }; intervals.push(h); return h; },
    clearInterval: (h) => { if (h) h.cleared = true; },
    setTimeout: (fn, ms) => ({ fn, ms, cleared: false }),
    clearTimeout: (h) => { if (h) h.cleared = true; },
    initViewer: () => {},
  };
  if (useFetchSse) {
    sandbox.TextDecoder = globalThis.TextDecoder;
    sandbox.ReadableStream = globalThis.ReadableStream;
  }
  const windowListeners = new Map();
  sandbox.window = sandbox;
  sandbox.location = { protocol: 'http:', host: 'localhost:8080', hostname: 'localhost', origin: 'http://localhost:8080', search };
  sandbox.addEventListener = (type, fn) => {
    if (!windowListeners.has(type)) windowListeners.set(type, []);
    windowListeners.get(type).push(fn);
  };
  sandbox.OBS_LOCAL_ENV = { TWITCH_CHANNEL: 'testchannel', OBS_SCENE_NAMES: { intermission: 'Break' } };
  sandbox.OBSWidgetsEnv = {
    API_BASE: '',
    OBS_SCENE_NAMES: { starting: 'Starting', liveMain: 'Live Main', liveChat: 'Live Chat', ending: 'Ending', intermission: 'Break' },
    configReady: Promise.resolve(configReadyData),
  };
  sandbox.OBSWidgetsClient = {
    createManagedObsClient(opts) {
      sharedObsCallbacks = opts;
      return {
        connect() {},
        async call(method, params) { return sharedObsInstance.call(method, params); },
        get connected() { return sharedObsConnected; },
        get instance() { return sharedObsConnected ? sharedObsInstance : null; },
      };
    },
  };

  const ctx = vm.createContext(sandbox);
  vm.runInContext(HUB_CLIENT_CODE_FOR_SM, ctx, { filename: 'shared/obs-hub-client.js' });
  for (const name of ALL_VIEWER_SCRIPTS) {
    const code = fs.readFileSync(path.join(JS_DIR, name), 'utf8');
    vm.runInContext(code, ctx, { filename: name });
  }
  return {
    ctx, doc, body, stage, cmdCalls, sharedObsCalls, intervals, windowListeners,
    dispatchWindowEvent(type) {
      for (const fn of (windowListeners.get(type) || [])) fn();
    },
    triggerSharedConnect() {
      sharedObsConnected = true;
      if (sharedObsCallbacks && sharedObsCallbacks.setupListeners) sharedObsCallbacks.setupListeners(sharedObsInstance);
      if (sharedObsCallbacks && sharedObsCallbacks.onConnected) sharedObsCallbacks.onConnected(sharedObsInstance);
    },
    triggerSharedDisconnect() {
      sharedObsConnected = false;
      if (sharedObsCallbacks && sharedObsCallbacks.onDisconnected) sharedObsCallbacks.onDisconnected();
    },
  };
}

test('Phase 2a: Hub mode ignores shared CommentViewerObsClient events (no double-firing) and routes commands via Hub API', async () => {
  const h = createHubStreamerHarness({ configReadyData: { obs_hub_enabled: true } });
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));

  assert.equal(MockHubWebSocket.instances.length, 1);
  const es = MockHubWebSocket.instances[0];
  es.triggerOpen();
  es.emit('snapshot', {
    ok: true,
    state: 'connected',
    epoch: 1,
    seq: 1,
    current_program_scene: 'Live Main',
    scenes: ['Starting', 'Live Main', 'Break', 'Ending'],
    stream: { active: true, duration_ms: 5000 },
    last_error: null,
  });
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));

  assert.equal(h.ctx.StreamerMode.getState().obsConnected, true);
  assert.equal(h.doc.getElementById('sm-scene').textContent, 'Scene: Live Main');
  assert.equal(h.doc.getElementById('sm-live-badge').textContent, 'ON AIR');
  assert.equal(h.doc.getElementById('sm-vertical').textContent, '縦: ON');
  assert.equal(h.doc.getElementById('sm-btn-intermission').disabled, false);
  assert.equal(h.doc.getElementById('sm-btn-stop-stream').disabled, false);

  // translator-jimaku.js の共有クライアントから切断通知が来ても Hub モード中は完全無視される (T1)
  h.triggerSharedDisconnect();
  h.triggerSharedConnect();
  assert.equal(h.ctx.StreamerMode.getState().obsConnected, true);
  assert.equal(h.sharedObsCalls.length, 0);

  // シーン切替イベント反映
  es.emit('scene_changed', { epoch: 1, seq: 2, scene_name: 'Live Chat' });
  assert.equal(h.doc.getElementById('sm-scene').textContent, 'Scene: Live Chat');

  // 中断用シーン切替 (2段階確認) -> SetCurrentProgramScene via Hub API
  h.cmdCalls.length = 0;
  h.doc.getElementById('sm-btn-intermission').click();
  h.doc.getElementById('sm-btn-intermission').click();
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));
  const switchCmd = h.cmdCalls.find(c => c.request_type === 'SetCurrentProgramScene');
  assert.ok(switchCmd);
  assert.deepEqual(switchCmd.request_data, { sceneName: 'Break' });

  // 緊急配信停止 -> GetOutputList -> StopOutput -> StopStream via Hub API
  h.cmdCalls.length = 0;
  h.doc.getElementById('sm-btn-stop-stream').click();
  const chk = h.doc.getElementById('sm-stop-confirm-chk');
  chk.checked = true;
  chk.dispatchEvent('change');
  h.doc.getElementById('sm-stop-confirm-exec').click();
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));
  const stopSeq = h.cmdCalls
    .map(c => c.request_type)
    .filter(m => m === 'GetOutputList' || m === 'StopOutput' || m === 'StopStream');
  assert.deepEqual(stopSeq.slice(0, 3), ['GetOutputList', 'StopOutput', 'StopStream']);
  assert.equal(h.ctx.StreamerMode.getState().stopInFlight, false);

  // ST-2: config_corrupt で操作無効化＆モーダル閉鎖 -> 修復後 connected で復帰
  h.doc.getElementById('sm-btn-stop-stream').click();
  assert.equal(h.doc.getElementById('sm-stop-modal').hidden, false);
  es.emit('snapshot', {
    ok: true,
    state: 'config_corrupt',
    epoch: 2,
    seq: 1,
    last_error: { category: 'config_corrupt', retryable: false, message: 'corrupt' },
  });
  assert.equal(h.ctx.StreamerMode.getState().obsConnected, false);
  assert.equal(h.doc.getElementById('sm-stop-modal').hidden, true);
  assert.equal(h.doc.getElementById('sm-btn-intermission').disabled, true);
  assert.equal(h.doc.getElementById('sm-btn-stop-stream').disabled, true);

  es.emit('snapshot', {
    ok: true,
    state: 'connected',
    epoch: 3,
    seq: 1,
    current_program_scene: 'Live Main',
    scenes: ['Live Main', 'Break'],
    stream: { active: true, duration_ms: 8000 },
    last_error: null,
  });
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));
  assert.equal(h.ctx.StreamerMode.getState().obsConnected, true);
  assert.equal(h.doc.getElementById('sm-btn-intermission').disabled, false);
  assert.equal(h.doc.getElementById('sm-btn-stop-stream').disabled, false);

  // Phase 2c: 共有 Hub は translator-jimaku.js が所有し、StreamerMode.destroy() では切断せず beforeunload で切断される
  h.ctx.StreamerMode.destroy();
  assert.equal(es.closed, false);
  h.dispatchWindowEvent('beforeunload');
  assert.equal(es.closed, true);
});

test('Phase 3: ?obs_hub=0 is ignored and 4001 unauthorized WS does not fall back to direct client', async () => {
  const hRollback = createHubStreamerHarness({ search: '?mode=streamer&obs_hub=0' });
  assert.equal(MockHubWebSocket.instances.length, 1);
  assert.equal(MockHubEventSource.instances.length, 0);
  hRollback.triggerSharedConnect();
  await new Promise(r => setImmediate(r));
  assert.equal(hRollback.ctx.StreamerMode.getState().obsConnected, false);
  hRollback.ctx.StreamerMode.destroy();

  const hAuthFail = createHubStreamerHarness({ configReadyData: { obs_hub_enabled: true } });
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));
  assert.equal(MockHubWebSocket.instances.length, 1);
  MockHubWebSocket.instances[0].triggerClose(4001, 'unauthorized');
  await new Promise(r => setImmediate(r));
  hAuthFail.triggerSharedConnect();
  await new Promise(r => setImmediate(r));
  assert.equal(hAuthFail.ctx.StreamerMode.getState().obsConnected, false);
  hAuthFail.ctx.StreamerMode.destroy();
});

test('Phase 2a ST-3: failed Hub command releases intermissionInFlight and stopInFlight cleanly', async () => {
  const h = createHubStreamerHarness({
    configReadyData: { obs_hub_enabled: true },
    commandHandler: async (parsed) => {
      if (parsed.request_type === 'GetStreamStatus') {
        return { ok: true, status: 200, async json() { return { ok: true, epoch: 1, data: { outputActive: true, outputDuration: 1000, outputTotalFrames: 100, outputSkippedFrames: 0, outputCongestion: 0 } }; } };
      }
      if (parsed.request_type === 'GetOutputList') {
        return { ok: false, status: 504, async json() { return { ok: false, epoch: 1, error: { category: 'timeout', retryable: true, message: 'timeout' } }; } };
      }
      return { ok: true, status: 200, async json() { return { ok: false, epoch: 1, error: { category: 'obs_transient', retryable: true, obs_code: 207, message: 'not ready' } }; } };
    },
  });
  await new Promise(r => setImmediate(r));
  const es = MockHubWebSocket.instances[0];
  es.triggerOpen();
  es.emit('snapshot', {
    ok: true,
    state: 'connected',
    epoch: 1,
    seq: 1,
    current_program_scene: 'Live Main',
    scenes: ['Live Main', 'Break'],
    stream: { active: true, duration_ms: 1000 },
    last_error: null,
  });
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));

  h.doc.getElementById('sm-btn-intermission').click();
  h.doc.getElementById('sm-btn-intermission').click();
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));
  assert.equal(h.ctx.StreamerMode.getState().intermissionInFlight, false);
  assert.equal(h.doc.getElementById('sm-btn-intermission').disabled, false);

  h.doc.getElementById('sm-btn-stop-stream').click();
  const chk = h.doc.getElementById('sm-stop-confirm-chk');
  chk.checked = true;
  chk.dispatchEvent('change');
  h.doc.getElementById('sm-stop-confirm-exec').click();
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));
  assert.equal(h.ctx.StreamerMode.getState().stopInFlight, false);
  assert.equal(h.doc.getElementById('sm-btn-stop-stream').disabled, false);

  h.ctx.StreamerMode.destroy();
});

test('Phase 2a: beforeunload invokes destroy(), closing Hub WS and stopping timers', async () => {
  const h = createHubStreamerHarness({ configReadyData: { obs_hub_enabled: true } });
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));

  assert.equal(MockHubWebSocket.instances.length, 1);
  const es = MockHubWebSocket.instances[0];
  es.triggerOpen();
  es.emit('snapshot', {
    ok: true,
    state: 'connected',
    epoch: 1,
    seq: 1,
    current_program_scene: 'Live Main',
    scenes: ['Live Main', 'Break'],
    stream: { active: true, duration_ms: 5000 },
    last_error: null,
  });
  await new Promise(r => setImmediate(r));

  assert.equal(es.closed, false);
  const stBefore = h.ctx.StreamerMode.getState();
  const timersBefore = [stBefore.awayPollTimer, stBefore.elapsedTimer, stBefore.obsResyncTimer].filter(Boolean);
  assert.ok(timersBefore.length > 0);
  assert.ok(timersBefore.every(t => !t.cleared));

  h.dispatchWindowEvent('beforeunload');

  const stAfter = h.ctx.StreamerMode.getState();
  assert.equal(es.closed, true);
  assert.equal(stAfter.hubClient, null);
  assert.equal(stAfter.awayPollTimer, null);
  assert.equal(stAfter.elapsedTimer, null);
  assert.equal(stAfter.obsResyncTimer, null);
  assert.equal(timersBefore.every(t => t.cleared), true);
});

test('Phase 2a ST-3: disconnect/generation bump while awaiting GetOutputList aborts StopOutput/StopStream and releases stopInFlight', async () => {
  let resolveGetOutputList;
  let deferNextGetOutputList = false;
  let currentEpoch = 1;
  const h = createHubStreamerHarness({
    configReadyData: { obs_hub_enabled: true },
    commandHandler: async (parsed) => {
      if (parsed.request_type === 'GetStreamStatus') {
        return { ok: true, status: 200, async json() { return { ok: true, epoch: currentEpoch, data: { outputActive: true, outputDuration: 1000, outputTotalFrames: 100, outputSkippedFrames: 0, outputCongestion: 0 } }; } };
      }
      if (parsed.request_type === 'GetOutputList') {
        if (deferNextGetOutputList) {
          deferNextGetOutputList = false;
          return new Promise((resolve) => {
            resolveGetOutputList = () => resolve({
              ok: true,
              status: 200,
              async json() {
                return { ok: true, epoch: 1, data: { outputs: [{ outputName: 'Vertical Canvas Output', outputActive: true, outputFlags: { OBS_OUTPUT_SERVICE: true } }] } };
              },
            });
          });
        }
        return { ok: true, status: 200, async json() { return { ok: true, epoch: currentEpoch, data: { outputs: [] } }; } };
      }
      return { ok: true, status: 200, async json() { return { ok: true, epoch: currentEpoch, data: {} }; } };
    },
  });
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));

  const es = MockHubWebSocket.instances[0];
  es.triggerOpen();
  es.emit('snapshot', {
    ok: true,
    state: 'connected',
    epoch: 1,
    seq: 1,
    current_program_scene: 'Live Main',
    scenes: ['Live Main', 'Break'],
    stream: { active: true, duration_ms: 1000 },
    last_error: null,
  });
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));

  h.cmdCalls.length = 0;
  deferNextGetOutputList = true;
  h.doc.getElementById('sm-btn-stop-stream').click();
  const chk = h.doc.getElementById('sm-stop-confirm-chk');
  chk.checked = true;
  chk.dispatchEvent('change');
  h.doc.getElementById('sm-stop-confirm-exec').click();
  await new Promise(r => setImmediate(r));

  assert.equal(h.ctx.StreamerMode.getState().stopInFlight, true);
  assert.equal(typeof resolveGetOutputList, 'function');

  // Disconnect and reconnect (bumping obsGen) while GetOutputList is in flight
  currentEpoch = 2;
  es.emit('snapshot', {
    ok: true,
    state: 'disconnected',
    epoch: 2,
    seq: 1,
    last_error: { category: 'disconnected', retryable: true, message: 'lost' },
  });
  currentEpoch = 3;
  es.emit('snapshot', {
    ok: true,
    state: 'connected',
    epoch: 3,
    seq: 1,
    current_program_scene: 'Live Main',
    scenes: ['Live Main', 'Break'],
    stream: { active: true, duration_ms: 2000 },
    last_error: null,
  });

  resolveGetOutputList();
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));

  const stopCmds = h.cmdCalls.filter(c => c.request_type === 'StopOutput' || c.request_type === 'StopStream');
  assert.equal(stopCmds.length, 0);
  assert.equal(h.ctx.StreamerMode.getState().stopInFlight, false);
  assert.equal(h.doc.getElementById('sm-btn-stop-stream').disabled, false);

  h.ctx.StreamerMode.destroy();
});

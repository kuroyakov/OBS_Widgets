'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const REPO_ROOT = path.resolve(__dirname, '..', '..');
const CV_DIR = path.join(REPO_ROOT, 'CommentViewer');
const JS_DIR = path.join(CV_DIR, 'js');
const CSS_PATH = path.join(CV_DIR, 'css', 'style.css');
const ADMIN_JS_PATH = path.join(REPO_ROOT, 'Admin', 'js', 'admin.js');

class MockClassList {
  constructor() {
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
    this.classList = new MockClassList();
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

  appendChild(child) {
    if (!child) return child;
    if (child.parentNode) {
      child.parentNode.removeChild(child);
    }
    child.parentNode = this;
    this.children.push(child);
    return child;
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

  dispatchEvent(ev) {
    const fns = this.listeners.get(ev && ev.type) || [];
    for (const fn of fns) fn(ev);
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

function createViewerHarness({ search = '', fetchImpl = null } = {}) {
  const body = new MockElement('body');
  const stage = new MockElement('div');
  stage.id = 'viewer-stage';
  body.appendChild(stage);

  const doc = {
    body,
    activeElement: null,
    createElement: (tag) => new MockElement(tag),
    createElementNS: (_ns, tag) => new MockElement(tag),
    createTextNode: (text) => {
      const n = new MockElement('#text');
      n.textContent = String(text);
      return n;
    },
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

  const fetchCalls = [];
  const timeouts = [];
  const intervals = [];
  const ttsQueued = [];
  const feedLogRecords = [];
  const jimakuNotifications = [];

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
    }
    postMessage() {}
    close() {}
  }

  const localStorageStore = new Map();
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
    parseFloat,
    isNaN,
    encodeURIComponent,
    document: doc,
    localStorage: {
      getItem: (k) => (localStorageStore.has(k) ? localStorageStore.get(k) : null),
      setItem: (k, v) => { localStorageStore.set(k, String(v)); }
    },
    BroadcastChannel: MockBroadcastChannel,
    fetch: mockFetch,
    authFetch: mockFetch,
    setTimeout: (fn, ms) => {
      const handle = { id: timeouts.length + 1, fn, ms, cleared: false };
      timeouts.push(handle);
      return handle;
    },
    clearTimeout: (handle) => {
      if (handle && typeof handle === 'object') handle.cleared = true;
    },
    setInterval: (fn, ms) => {
      const handle = { id: intervals.length + 1, fn, ms, cleared: false };
      intervals.push(handle);
      return handle;
    },
    clearInterval: (handle) => {
      if (handle && typeof handle === 'object') handle.cleared = true;
    },
    sanitizeUsernameForSpeech: (name) => String(name || '匿名'),
    enqueueTts: (speech) => { ttsQueued.push(speech); },
    notifyForeignCommentToJimakuChan: (lang) => { jimakuNotifications.push(lang); },
    FeedLog: {
      record: (rec) => { feedLogRecords.push(rec); }
    },
    OBS_LOCAL_ENV: { TWITCH_CHANNEL: 'testchannel' },
    OBSWidgetsEnv: { API_BASE: '' },
    initViewer: () => {}
  };
  sandbox.window = sandbox;
  sandbox.location = {
    protocol: 'http:',
    host: 'localhost:8080',
    hostname: 'localhost',
    search
  };
  sandbox.addEventListener = () => {};

  const ctx = vm.createContext(sandbox);
  for (const name of ['state-settings.js', 'translator-jimaku.js', 'feed-renderer.js']) {
    const code = fs.readFileSync(path.join(JS_DIR, name), 'utf8');
    vm.runInContext(code, ctx, { filename: name });
  }
  // Override notifyForeignCommentToJimakuChan after translator-jimaku.js loads
  // so we can count calls precisely without real OBS Hub/fetch overhead.
  vm.runInContext(
    'notifyForeignCommentToJimakuChan = function(lang) { __jimakuSpy(lang); };',
    ctx
  );
  sandbox.__jimakuSpy = (lang) => { jimakuNotifications.push(lang); };

  return {
    ctx,
    doc,
    body,
    stage,
    fetchCalls,
    timeouts,
    ttsQueued,
    feedLogRecords,
    jimakuNotifications
  };
}

test('Comic theme CSS uses --cv-bg-color / --cv-text-color / --cv-font-size with fixed fallbacks and separates tail fill/stroke', () => {
  const css = fs.readFileSync(CSS_PATH, 'utf8');

  assert.match(css, /\.theme-comic\s+\.comment-bubble\s*\{[^}]*background:\s*var\(--cv-bg-color,\s*#000000\)/);
  assert.match(css, /\.theme-comic\s+\.comment-bubble\s+\.comment-body\s*\{[^}]*font-size:\s*var\(--cv-font-size,\s*15px\)/);
  assert.match(css, /\.theme-comic\s+\.comment-bubble\s+\.comment-body\s*\{[^}]*color:\s*var\(--cv-text-color,\s*#ffffff\)/);
  assert.match(css, /\.theme-comic\s+\.feed-item\.alert-card\s*\{[^}]*background:\s*var\(--cv-bg-color,\s*#000000\)/);
  assert.match(css, /\.theme-comic\s+\.alert-comment-body\s*\{[^}]*font-size:\s*var\(--cv-font-size,\s*16px\)/);
  assert.match(css, /\.theme-comic\s+\.alert-comment-body\s*\{[^}]*color:\s*var\(--cv-text-color,\s*#ffffff\)/);

  // Tail fill and open stroke follow CSS vars, and alert stroke overrides target .bubble-tail-stroke only
  assert.match(css, /\.theme-comic\s+\.bubble-tail\s+\.bubble-tail-fill\s*\{[^}]*fill:\s*var\(--cv-bg-color,\s*#000000\)/);
  assert.match(css, /\.theme-comic\s+\.bubble-tail\s+\.bubble-tail-stroke\s*\{[^}]*stroke:\s*var\(--cv-accent-color,\s*#ffffff\)/);
  assert.doesNotMatch(css, /\.bubble-tail\s+path\s*\{/);
  for (const [kind, color] of [
    ['redemption', '#10b981'],
    ['follow', '#ec4899'],
    ['sub', '#a855f7'],
    ['cheer', '#f59e0b'],
    ['raid', '#ef4444'],
    ['milestone', '#f97316']
  ]) {
    const re = new RegExp(`\\.alert-bubble-${kind}\\s+\\.bubble-tail\\s+\\.bubble-tail-stroke\\s*\\{\\s*stroke:\\s*${color};`);
    assert.match(css, re, `alert-bubble-${kind} tail stroke`);
  }

  // createBubbleTailSvg produces fill path + open stroke path with no hardcoded colors and no <line>
  const h = createViewerHarness();
  const svg = h.ctx.createBubbleTailSvg();
  assert.equal(svg.getAttribute('class'), 'bubble-tail');
  assert.equal(svg.querySelectorAll('line').length, 0);
  const fillPath = svg.querySelector('.bubble-tail-fill');
  const strokePath = svg.querySelector('.bubble-tail-stroke');
  assert.ok(fillPath, 'fill path exists');
  assert.ok(strokePath, 'stroke path exists');
  assert.equal(fillPath.getAttribute('fill'), null);
  assert.equal(fillPath.getAttribute('stroke'), null);
  assert.equal(strokePath.getAttribute('fill'), null);
  assert.equal(strokePath.getAttribute('stroke'), null);
  assert.match(fillPath.getAttribute('d'), /Z$/);
  assert.doesNotMatch(strokePath.getAttribute('d'), /Z$/);
});

test('Theme switch default <-> comic re-renders existing comments & alerts without re-firing side effects and preserves timers/dataset', async () => {
  const h = createViewerHarness({
    fetchImpl: async (url) => {
      if (url.endsWith('/api/translate')) {
        return {
          ok: true,
          status: 200,
          async json() { return { translated_text: 'やあみんな', detected_lang: 'en' }; }
        };
      }
      return { ok: true, status: 200, async json() { return {}; } };
    }
  });

  // Enable auto-hide to verify timer preservation across in-place re-render
  h.ctx.applySettingsToUI({ theme: 'default', hide_after_sec: 10 }, false);

  await h.ctx.handleIncomingChat({
    platform: 'twitch',
    messageId: 'msg-1',
    userLogin: 'alice',
    userName: 'Alice',
    userColor: '#ff00aa',
    avatarUrl: 'https://example.com/alice.png',
    badges: [{ label: 'MOD', cls: 'badge-mod' }],
    fragments: [{ type: 'text', text: 'Great stream everyone!' }],
    rawText: 'Great stream everyone!'
  });

  await h.ctx.handleIncomingAlert({
    platform: 'twitch',
    alertId: 'alert-1',
    kind: 'cheer',
    typeLabel: '100 BITS',
    titleText: 'Bob さんが 100 ビッツを送りました',
    userInput: '応援しています！',
    userName: 'Bob',
    userLogin: 'bob',
    avatarUrl: 'https://example.com/bob.png'
  });

  assert.equal(h.stage.children.length, 2);
  const commentCard = h.stage.children[0];
  const alertCard = h.stage.children[1];
  assert.equal(commentCard.dataset.messageId, 'msg-1');
  assert.equal(commentCard.dataset.userLogin, 'alice');
  assert.equal(commentCard.querySelector('.comment-bubble'), null);
  assert.equal(alertCard.querySelector('.alert-bubble'), null);
  assert.equal(commentCard.classList.contains('no-pop-in'), false);

  // Snapshot side-effect counts before theme switch
  const ttsBefore = h.ttsQueued.length;
  const feedLogBefore = h.feedLogRecords.length;
  const jimakuBefore = h.jimakuNotifications.length;
  const visitFetchesBefore = h.fetchCalls.filter(c => c.url.includes('/api/comment-viewer/users/visit')).length;
  assert.equal(ttsBefore, 2);
  assert.equal(feedLogBefore, 2);
  assert.equal(jimakuBefore, 1);
  assert.equal(visitFetchesBefore, 1);

  // Calling applyTheme with same effective theme ('default') is a no-op
  h.ctx.applyTheme('default');
  assert.equal(commentCard.classList.contains('no-pop-in'), false);

  // Switch default -> comic
  h.ctx.applySettingsToUI({ theme: 'comic' }, false);

  // Same DOM elements rebuilt in place
  assert.equal(h.stage.children[0], commentCard);
  assert.equal(h.stage.children[1], alertCard);
  assert.equal(commentCard.dataset.messageId, 'msg-1');
  assert.equal(commentCard.dataset.userLogin, 'alice');
  assert.equal(commentCard.classList.contains('no-pop-in'), true);
  assert.equal(alertCard.classList.contains('no-pop-in'), true);

  // Comic DOM structure present
  assert.ok(commentCard.querySelector('.author-pill'));
  assert.ok(commentCard.querySelector('.comment-bubble'));
  assert.ok(commentCard.querySelector('.bubble-tail-fill'));
  assert.ok(commentCard.querySelector('.bubble-tail-stroke'));
  assert.equal(commentCard.querySelector('.lang-badge').textContent, '🌐 EN→JA');
  assert.ok(alertCard.querySelector('.alert-bubble-cheer'));
  assert.ok(alertCard.querySelector('.alert-action-line'));
  assert.equal(alertCard.querySelector('.alert-comment-body').textContent, '応援しています！');

  // Zero side effects re-fired
  assert.equal(h.ttsQueued.length, ttsBefore);
  assert.equal(h.feedLogRecords.length, feedLogBefore);
  assert.equal(h.jimakuNotifications.length, jimakuBefore);
  assert.equal(h.fetchCalls.filter(c => c.url.includes('/api/comment-viewer/users/visit')).length, visitFetchesBefore);

  // Switch comic -> default
  h.ctx.applyTheme('default');
  assert.equal(h.stage.children[0], commentCard);
  assert.equal(h.stage.children[1], alertCard);
  assert.equal(commentCard.querySelector('.comment-bubble'), null);
  assert.equal(commentCard.querySelector('.user-name').textContent, 'Alice');
  assert.equal(alertCard.querySelector('.alert-bubble'), null);
  assert.equal(alertCard.querySelector('.alert-message').textContent, '応援しています！');
  assert.equal(commentCard.classList.contains('no-pop-in'), true);

  // Still zero side effects re-fired
  assert.equal(h.ttsQueued.length, ttsBefore);
  assert.equal(h.feedLogRecords.length, feedLogBefore);
  assert.equal(h.jimakuNotifications.length, jimakuBefore);

  // Auto-hide timer registered before theme switch still removes the same card element
  const autoHideTimers = h.timeouts.filter(t => t.ms === 10000);
  assert.equal(autoHideTimers.length, 2);
  autoHideTimers[0].fn();
  assert.equal(commentCard.classList.contains('fading-out'), true);
  // Another theme switch preserves fading-out state
  h.ctx.applyTheme('comic');
  assert.equal(commentCard.classList.contains('fading-out'), true);
  const removeTimer = h.timeouts.find(t => t.ms === 420);
  assert.ok(removeTimer);
  removeTimer.fn();
  assert.equal(commentCard.parentNode, null);
  assert.equal(h.stage.children.length, 1);
});

test('Comments before and after theme switch render properly and continue calling enqueueTts', async () => {
  const h = createViewerHarness();

  await h.ctx.handleIncomingChat({
    platform: 'twitch',
    messageId: 'before-1',
    userLogin: 'u1',
    userName: 'User1',
    fragments: [{ type: 'text', text: '切替前のコメント' }],
    rawText: '切替前のコメント'
  });

  h.ctx.applySettingsToUI({ theme: 'comic' }, false);

  await h.ctx.handleIncomingChat({
    platform: 'twitch',
    messageId: 'after-1',
    userLogin: 'u2',
    userName: 'User2',
    fragments: [{ type: 'text', text: '切替後のコメント' }],
    rawText: '切替後のコメント'
  });

  assert.equal(h.stage.children.length, 2);
  assert.ok(h.stage.children[0].querySelector('.comment-bubble'));
  assert.ok(h.stage.children[1].querySelector('.comment-bubble'));
  assert.deepEqual(h.ttsQueued, ['切替前のコメント', '切替後のコメント']);
});

test('Streamer mode (?mode=streamer) does not re-render existing cards on theme switch', async () => {
  const h = createViewerHarness({ search: '?mode=streamer' });

  await h.ctx.handleIncomingChat({
    platform: 'twitch',
    messageId: 'st-1',
    userLogin: 'alice',
    userName: 'Alice',
    fragments: [{ type: 'text', text: '配信者モードテスト' }],
    rawText: '配信者モードテスト'
  });

  const card = h.stage.children[0];
  assert.equal(card.classList.contains('streamer-comment-card'), true);
  const originalHeader = card.querySelector('.comment-header');

  h.ctx.applySettingsToUI({ theme: 'comic' }, false);
  h.ctx.applyTheme('default');

  assert.equal(h.stage.children[0], card);
  assert.equal(card.classList.contains('streamer-comment-card'), true);
  assert.equal(card.querySelector('.comment-header'), originalHeader);
  assert.equal(card.querySelector('.comment-bubble'), null);
  assert.equal(card.classList.contains('no-pop-in'), false);
});

test('Admin preview supports 3-digit HEX, opacity clamping, and comic speech bubble preview', () => {
  const adminSrc = fs.readFileSync(ADMIN_JS_PATH, 'utf8');
  const stage = new MockElement('div');
  stage.id = 'style-preview-stage';

  const doc = {
    createElement: (tag) => new MockElement(tag),
    createElementNS: (_ns, tag) => new MockElement(tag),
    createTextNode: (text) => {
      const n = new MockElement('#text');
      n.textContent = String(text);
      return n;
    },
    getElementById: (id) => (id === 'style-preview-stage' ? stage : null),
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener: () => {}
  };

  // Extract sanitizeHexPreview, hexToRgbaPreview, renderStylePreview verbatim from Admin/js/admin.js
  const startIdx = adminSrc.indexOf('function sanitizeHexPreview(');
  const endIdx = adminSrc.indexOf('async function saveActiveStyle()');
  assert.ok(startIdx > 0 && endIdx > startIdx, 'preview functions found in Admin/js/admin.js');
  const snippet = adminSrc.slice(startIdx, endIdx);

  let activeStyleObj = {};
  const state = { activeStyleWidget: 'comment_viewer' };
  const sandbox = {
    document: doc,
    state,
    getActiveStyleObj: () => activeStyleObj,
    Math,
    Number,
    String,
    parseInt
  };
  const ctx = vm.createContext(sandbox);
  vm.runInContext(
    `${snippet}\nthis.__exports = { sanitizeHexPreview, hexToRgbaPreview, renderStylePreview };`,
    ctx,
    { filename: 'admin-preview-slice.js' }
  );
  const { hexToRgbaPreview, renderStylePreview } = ctx.__exports;

  // 3-digit HEX + 6-digit HEX + opacity clamping
  assert.equal(hexToRgbaPreview('#abc', 0.5), 'rgba(170, 187, 204, 0.5)');
  assert.equal(hexToRgbaPreview('#f0a', 1.5), 'rgba(255, 0, 170, 1)');
  assert.equal(hexToRgbaPreview('#0f0', -0.2), 'rgba(0, 255, 0, 0)');
  assert.equal(hexToRgbaPreview('#112233', 0), 'rgba(17, 34, 51, 0)');
  assert.equal(hexToRgbaPreview('#112233', undefined), 'rgba(17, 34, 51, 0.8)');
  assert.equal(hexToRgbaPreview('invalid', 0.7), 'rgba(15, 23, 42, 0.7)');

  // Comic preview reflects 3-digit HEX bg/text/accent and separated tail fill/stroke
  activeStyleObj = {
    preset: 'comic',
    bg_color: '#123',
    bg_opacity: 0.75,
    text_color: '#fed',
    accent_color: '#0af',
    font_size: 20
  };
  renderStylePreview();

  const comicWrap = stage.querySelector('.cv-preview-comic');
  assert.ok(comicWrap, 'comic preview wrapper rendered');
  const bubble = comicWrap.querySelector('.comment-bubble');
  assert.ok(bubble);
  assert.equal(bubble.style.background, 'rgba(17, 34, 51, 0.75)');
  assert.equal(bubble.style.border, '2px solid #0af');
  const body = comicWrap.querySelector('.comment-body');
  assert.equal(body.style.color, '#fed');
  assert.equal(body.style.fontSize, '20px');
  const fillPath = comicWrap.querySelector('.bubble-tail-fill');
  const strokePath = comicWrap.querySelector('.bubble-tail-stroke');
  assert.equal(fillPath.getAttribute('fill'), 'rgba(17, 34, 51, 0.75)');
  assert.equal(strokePath.getAttribute('stroke'), '#0af');
  assert.doesNotMatch(strokePath.getAttribute('d'), /Z$/);

  // Default preview renders standard card
  activeStyleObj = {
    preset: 'default',
    bg_color: '#000',
    bg_opacity: 0.8,
    text_color: '#fff',
    accent_color: '#a855f7',
    font_size: 16
  };
  renderStylePreview();
  assert.ok(stage.querySelector('.cv-preview-default'));
  assert.equal(stage.querySelector('.cv-preview-comic'), null);
});

test('CommentViewer/js/settings.js saveSettingsFromForm atomically saves viewer_settings and widget_styles.comment_viewer.preset', async () => {
  const elements = new Map();
  const makeEl = (id, init = {}) => {
    const el = new MockElement('input');
    el.id = id;
    Object.assign(el, init);
    elements.set(id, el);
    return el;
  };

  const selTheme = makeEl('sel-theme', { value: 'comic' });
  makeEl('chk-tts-enabled', { checked: true });
  makeEl('chk-translate-enabled', { checked: true });
  makeEl('sel-speaker', { value: '3' });
  makeEl('rng-speed', { value: '1.05' });
  makeEl('lbl-speed');
  makeEl('rng-volume', { value: '1.0' });
  makeEl('lbl-volume');
  makeEl('chk-read-user', { checked: false });
  makeEl('chk-read-alerts', { checked: true });
  makeEl('hud-log');

  const postRequests = [];
  const mockFetch = async (url, opts = {}) => {
    if (opts && opts.method === 'POST') {
      postRequests.push({ url: String(url), body: JSON.parse(opts.body) });
    }
    return {
      ok: true,
      status: 200,
      async json() { return { status: 'saved' }; }
    };
  };

  class MockBroadcastChannel {
    constructor(name) { this.name = name; }
    postMessage() {}
    close() {}
  }

  const sandbox = {
    console: { log() {}, info() {}, warn() {}, error() {} },
    Date,
    Number,
    String,
    Boolean,
    Array,
    Object,
    JSON,
    parseInt,
    parseFloat,
    document: {
      activeElement: null,
      getElementById: (id) => elements.get(id) || null,
      querySelectorAll: () => [],
      querySelector: () => null,
      createElement: (tag) => new MockElement(tag),
      addEventListener: () => {}
    },
    localStorage: { getItem: () => null, setItem: () => {} },
    BroadcastChannel: MockBroadcastChannel,
    fetch: mockFetch,
    authFetch: mockFetch,
    setInterval: () => 1,
    clearInterval: () => {},
    setTimeout: () => 1,
    clearTimeout: () => {},
    OBSWidgetsEnv: { API_BASE: '' }
  };
  sandbox.window = sandbox;
  sandbox.location = { protocol: 'http:', host: 'localhost:8080', port: '8080' };

  const ctx = vm.createContext(sandbox);
  const settingsCode = fs.readFileSync(path.join(JS_DIR, 'settings.js'), 'utf8');
  vm.runInContext(settingsCode, ctx, { filename: 'settings.js' });

  await ctx.saveSettingsFromForm();
  assert.equal(postRequests.length, 1);
  assert.equal(postRequests[0].url, '/api/twitch/save-config');
  assert.equal(postRequests[0].body.viewer_settings.theme, 'comic');
  assert.deepEqual(postRequests[0].body.widget_styles, {
    comment_viewer: { preset: 'comic' }
  });

  // Invalid theme value normalizes to 'default' in both keys
  selTheme.value = 'unexpected';
  await ctx.saveSettingsFromForm();
  assert.equal(postRequests.length, 2);
  assert.equal(postRequests[1].body.viewer_settings.theme, 'default');
  assert.deepEqual(postRequests[1].body.widget_styles, {
    comment_viewer: { preset: 'default' }
  });
});

test('translator-jimaku.js Stage 3 MyMemory fetch enforces 5s AbortController timeout and does not stall subsequent chats', async () => {
  let mmSignal = null;
  let mmAborted = false;

  const h = createViewerHarness({
    fetchImpl: async (url, opts = {}) => {
      if (url.includes('translate.googleapis.com')) {
        throw new Error('GTX unavailable');
      }
      if (url.endsWith('/api/translate')) {
        return { ok: false, status: 503, async json() { return {}; } };
      }
      if (url.includes('api.mymemory.translated.net')) {
        mmSignal = opts && opts.signal;
        return new Promise((_resolve, reject) => {
          if (mmSignal) {
            mmSignal.addEventListener('abort', () => {
              mmAborted = true;
              reject(new Error('Aborted'));
            });
          }
        });
      }
      return { ok: true, status: 200, async json() { return {}; } };
    }
  });

  const pendingChat = h.ctx.handleIncomingChat({
    platform: 'twitch',
    messageId: 'en-hang-1',
    userLogin: 'viewer1',
    userName: 'Viewer1',
    fragments: [{ type: 'text', text: 'This sentence should hit MyMemory stage' }],
    rawText: 'This sentence should hit MyMemory stage'
  });

  // Wait microtasks until Stage 3 MyMemory fetch is called
  for (let i = 0; i < 20 && !mmSignal; i += 1) {
    await new Promise(r => setImmediate(r));
  }
  assert.ok(mmSignal, 'MyMemory fetch received AbortSignal');
  const mmTimer = h.timeouts.findLast(t => t.ms === 5000 && !t.cleared);
  assert.ok(mmTimer, '5000ms abort timer registered for Stage 3 MyMemory');

  // Fire the 5s timeout -> aborts fetch and lets pipeline finish cleanly
  mmTimer.fn();
  await pendingChat;

  assert.equal(mmAborted, true);
  assert.equal(mmTimer.cleared, true, 'timeout cleared in finally');

  // Subsequent Japanese comment still renders and queues TTS without stalling
  await h.ctx.handleIncomingChat({
    platform: 'twitch',
    messageId: 'jp-after-timeout',
    userLogin: 'viewer2',
    userName: 'Viewer2',
    fragments: [{ type: 'text', text: 'タイムアウト後も表示される' }],
    rawText: 'タイムアウト後も表示される'
  });

  assert.equal(h.stage.children.length, 2);
  assert.equal(h.ttsQueued[h.ttsQueued.length - 1], 'タイムアウト後も表示される');
});

test('Admin style editor: repeated saves reflect subsequent input edits and preset switches in preview and payload', async () => {
  const adminSrc = fs.readFileSync(ADMIN_JS_PATH, 'utf8');

  const presetsStart = adminSrc.indexOf('const STYLE_PRESETS = {');
  const presetsEnd = adminSrc.indexOf('const STYLE_OPEN_URLS = {');
  assert.ok(presetsStart > 0 && presetsEnd > presetsStart, 'STYLE_PRESETS / STYLE_FIELD_DEFS found');

  const editorStart = adminSrc.indexOf('function getActiveStyleObj()');
  const editorEnd = adminSrc.indexOf('// --- Ticker Editor ---');
  assert.ok(editorStart > 0 && editorEnd > editorStart, 'style editor functions found');

  const presetsSnippet = adminSrc.slice(presetsStart, presetsEnd);
  const editorSnippet = adminSrc.slice(editorStart, editorEnd);

  const presetsWrap = new MockElement('div');
  presetsWrap.id = 'style-preset-buttons';
  const fieldsWrap = new MockElement('div');
  fieldsWrap.id = 'style-fields-container';
  const cssInput = new MockElement('textarea');
  cssInput.id = 'style-custom-css';
  cssInput.value = '';
  const cssCount = new MockElement('span');
  cssCount.id = 'style-css-count';
  const stage = new MockElement('div');
  stage.id = 'style-preview-stage';

  const byId = new Map([
    ['style-preset-buttons', presetsWrap],
    ['style-fields-container', fieldsWrap],
    ['style-custom-css', cssInput],
    ['style-css-count', cssCount],
    ['style-preview-stage', stage],
  ]);

  const doc = {
    createElement: (tag) => new MockElement(tag),
    createElementNS: (_ns, tag) => new MockElement(tag),
    createTextNode: (text) => {
      const n = new MockElement('#text');
      n.textContent = String(text);
      return n;
    },
    getElementById: (id) => byId.get(id) || null,
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener: () => {}
  };

  const savedPayloads = [];
  const broadcastMessages = [];
  const styleBroadcasts = [];

  class FakeBroadcastChannel {
    constructor(name) {
      this.name = name;
    }
    postMessage(msg) {
      broadcastMessages.push({ channel: this.name, msg: JSON.parse(JSON.stringify(msg)) });
    }
    close() {}
  }

  const state = {
    activeStyleWidget: 'comment_viewer',
    widgetStyles: {}
  };

  const sandbox = {
    document: doc,
    window: {
      OBSWidgetStyle: {
        broadcastStyleUpdate: (wkey, styleObj) => {
          styleBroadcasts.push({ wkey, styleObj: { ...styleObj } });
        }
      }
    },
    BroadcastChannel: FakeBroadcastChannel,
    state,
    apiSaveConfig: async (payload) => {
      savedPayloads.push(JSON.parse(JSON.stringify(payload)));
      return { ok: true };
    },
    showToast: () => {},
    refreshDashboardConfig: async () => true,
    Math,
    Number,
    String,
    Object,
    parseInt
  };

  const ctx = vm.createContext(sandbox);
  vm.runInContext(
    `${presetsSnippet}\n${editorSnippet}\nthis.__exports = { getActiveStyleObj, renderStyleEditor, renderStylePreview, saveActiveStyle };`,
    ctx,
    { filename: 'admin-style-editor-slice.js' }
  );
  const { renderStyleEditor, saveActiveStyle } = ctx.__exports;

  // Initial render
  renderStyleEditor();
  assert.ok(stage.querySelector('.cv-preview-default'));

  // 1. Switch to comic preset, change text color, and save (1st save)
  const comicBtn1 = presetsWrap.children.find((b) => b.textContent === 'コミック吹き出し');
  assert.ok(comicBtn1, 'comic preset button exists');
  comicBtn1.dispatchEvent({ type: 'click' });
  assert.ok(stage.querySelector('.cv-preview-comic'));

  const textColorPicker1 = fieldsWrap.querySelector('#style-field-comment_viewer-text_color');
  assert.ok(textColorPicker1, 'text_color picker exists');
  textColorPicker1.value = '#112233';
  textColorPicker1.dispatchEvent({ type: 'input' });
  assert.equal(stage.querySelector('.comment-body').style.color, '#112233');

  await saveActiveStyle();
  assert.equal(savedPayloads.length, 1);
  assert.equal(savedPayloads[0].widget_styles.comment_viewer.preset, 'comic');
  assert.equal(savedPayloads[0].widget_styles.comment_viewer.text_color, '#112233');
  assert.equal(savedPayloads[0].viewer_settings.theme, 'comic');

  // 2. Without re-rendering editor, change text color again -> preview & 2nd save must reflect new value
  textColorPicker1.value = '#445566';
  textColorPicker1.dispatchEvent({ type: 'input' });
  assert.equal(stage.querySelector('.comment-body').style.color, '#445566');

  await saveActiveStyle();
  assert.equal(savedPayloads.length, 2);
  assert.equal(savedPayloads[1].widget_styles.comment_viewer.preset, 'comic');
  assert.equal(savedPayloads[1].widget_styles.comment_viewer.text_color, '#445566');
  assert.equal(savedPayloads[1].viewer_settings.theme, 'comic');

  // 3. After 2nd save, click "スタンダード" preset -> preview & 3rd save must switch back to default
  const defaultBtn = presetsWrap.children.find((b) => b.textContent === 'スタンダード');
  assert.ok(defaultBtn, 'default preset button exists');
  defaultBtn.dispatchEvent({ type: 'click' });
  assert.ok(stage.querySelector('.cv-preview-default'));
  assert.equal(stage.querySelector('.cv-preview-comic'), null);

  await saveActiveStyle();
  assert.equal(savedPayloads.length, 3);
  assert.equal(savedPayloads[2].widget_styles.comment_viewer.preset, 'default');
  assert.equal(savedPayloads[2].viewer_settings.theme, 'default');
  assert.deepEqual(
    broadcastMessages[broadcastMessages.length - 1],
    {
      channel: 'obs_widgets_comment_viewer_v1',
      msg: { type: 'update_settings', settings: { theme: 'default' } }
    }
  );
  assert.equal(styleBroadcasts[styleBroadcasts.length - 1].styleObj.preset, 'default');
});

test('Admin style editor: comment_viewer preset switch preserves user colors/size/opacity and renders comic tail preview', () => {
  const adminSrc = fs.readFileSync(ADMIN_JS_PATH, 'utf8');

  const presetsStart = adminSrc.indexOf('const STYLE_PRESETS = {');
  const presetsEnd = adminSrc.indexOf('const STYLE_OPEN_URLS = {');
  assert.ok(presetsStart > 0 && presetsEnd > presetsStart, 'STYLE_PRESETS and STYLE_FIELD_DEFS found');
  const presetsSnippet = adminSrc.slice(presetsStart, presetsEnd);

  const editorStart = adminSrc.indexOf('function getActiveStyleObj()');
  const editorEnd = adminSrc.indexOf('async function saveActiveStyle()');
  assert.ok(editorStart > 0 && editorEnd > editorStart, 'style editor functions found');
  const editorSnippet = adminSrc.slice(editorStart, editorEnd);

  const presetsWrap = new MockElement('div');
  presetsWrap.id = 'style-preset-buttons';
  const fieldsWrap = new MockElement('div');
  fieldsWrap.id = 'style-fields-container';
  const cssInput = new MockElement('textarea');
  cssInput.id = 'style-custom-css';
  const cssCount = new MockElement('span');
  cssCount.id = 'style-css-count';
  const stage = new MockElement('div');
  stage.id = 'style-preview-stage';

  const byId = {
    'style-preset-buttons': presetsWrap,
    'style-fields-container': fieldsWrap,
    'style-custom-css': cssInput,
    'style-css-count': cssCount,
    'style-preview-stage': stage
  };

  const doc = {
    createElement: (tag) => new MockElement(tag),
    createElementNS: (_ns, tag) => new MockElement(tag),
    createTextNode: (text) => {
      const n = new MockElement('#text');
      n.textContent = String(text);
      return n;
    },
    getElementById: (id) => byId[id] || null,
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener: () => {}
  };

  const state = {
    activeStyleWidget: 'comment_viewer',
    widgetStyles: {
      comment_viewer: {
        preset: 'default',
        font_size: 24,
        text_color: '#11ee22',
        bg_color: '#223344',
        bg_opacity: 0.65,
        accent_color: '#ff00aa',
        custom_css: '.comment-body { letter-spacing: 0.05em; }'
      }
    }
  };

  const ctx = vm.createContext({
    document: doc,
    state,
    Math,
    Number,
    String,
    Object,
    parseInt
  });
  vm.runInContext(
    `${presetsSnippet}\n${editorSnippet}\nthis.__exports = { STYLE_PRESETS, getActiveStyleObj, renderStyleEditor };`,
    ctx,
    { filename: 'admin-preset-preserve-slice.js' }
  );
  const { STYLE_PRESETS, getActiveStyleObj, renderStyleEditor } = ctx.__exports;

  // Initial render (default)
  renderStyleEditor();
  assert.ok(stage.querySelector('.cv-preview-default'));
  assert.equal(stage.querySelector('.cv-preview-comic'), null);

  // Switch default -> comic: user settings must be preserved, preview must switch to comic speech bubble with tail
  const comicBtn = presetsWrap.children.find((b) => b.textContent === 'コミック吹き出し');
  assert.ok(comicBtn, 'comic preset button exists');
  comicBtn.dispatchEvent({ type: 'click' });

  const afterComic = getActiveStyleObj();
  assert.equal(afterComic.preset, 'comic');
  assert.equal(afterComic.font_size, 24);
  assert.equal(afterComic.text_color, '#11ee22');
  assert.equal(afterComic.bg_color, '#223344');
  assert.equal(afterComic.bg_opacity, 0.65);
  assert.equal(afterComic.accent_color, '#ff00aa');
  assert.equal(afterComic.custom_css, '.comment-body { letter-spacing: 0.05em; }');

  // Verify comic preview shape (speech bubble + tail) & preserved user colors
  assert.equal(stage.querySelector('.cv-preview-default'), null);
  const comicWrap = stage.querySelector('.cv-preview-comic');
  assert.ok(comicWrap, 'comic preview wrapper rendered');
  const bubble = comicWrap.querySelector('.comment-bubble');
  assert.ok(bubble, 'comic bubble rendered');
  assert.equal(bubble.style.transform, 'skewX(-10deg)');
  assert.equal(bubble.style.borderRadius, '3px');
  assert.equal(bubble.style.width, 'fit-content');
  assert.equal(bubble.style.background, 'rgba(34, 51, 68, 0.65)');
  assert.equal(bubble.style.border, '2px solid #ff00aa');
  const body = comicWrap.querySelector('.comment-body');
  assert.equal(body.style.color, '#11ee22');
  assert.equal(body.style.fontSize, '24px');
  const tail = comicWrap.querySelector('.bubble-tail');
  assert.ok(tail, 'bubble tail svg rendered');
  assert.equal(comicWrap.querySelector('.bubble-tail-fill').getAttribute('fill'), 'rgba(34, 51, 68, 0.65)');
  assert.equal(comicWrap.querySelector('.bubble-tail-stroke').getAttribute('stroke'), '#ff00aa');

  // Switch comic -> default: user settings must still be preserved
  const defaultBtn = presetsWrap.children.find((b) => b.textContent === 'スタンダード');
  assert.ok(defaultBtn, 'default preset button exists');
  defaultBtn.dispatchEvent({ type: 'click' });

  const afterDefault = getActiveStyleObj();
  assert.equal(afterDefault.preset, 'default');
  assert.equal(afterDefault.font_size, 24);
  assert.equal(afterDefault.text_color, '#11ee22');
  assert.equal(afterDefault.bg_color, '#223344');
  assert.equal(afterDefault.bg_opacity, 0.65);
  assert.equal(afterDefault.accent_color, '#ff00aa');
  assert.equal(afterDefault.custom_css, '.comment-body { letter-spacing: 0.05em; }');
  assert.ok(stage.querySelector('.cv-preview-default'));
  assert.equal(stage.querySelector('.cv-preview-comic'), null);

  // Reset to defaults still restores STYLE_PRESETS.comment_viewer.default.values
  state.widgetStyles.comment_viewer = { ...STYLE_PRESETS.comment_viewer.default.values, custom_css: '' };
  renderStyleEditor();
  const afterReset = getActiveStyleObj();
  assert.equal(afterReset.preset, 'default');
  assert.equal(afterReset.font_size, 16);
  assert.equal(afterReset.text_color, '#f8fafc');
  assert.equal(afterReset.bg_color, '#0f1118');
  assert.equal(afterReset.bg_opacity, 0.84);
  assert.equal(afterReset.accent_color, '#a855f7');
  assert.equal(afterReset.custom_css, '');
});

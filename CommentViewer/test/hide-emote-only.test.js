'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT_DIR = path.resolve(__dirname, '..');
const JS_DIR = path.join(ROOT_DIR, 'js');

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
    this.checked = false;
    this.value = '';
    this.src = '';
    this.alt = '';
    this.title = '';
    this.disabled = false;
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
  get firstElementChild() {
    return this.children[0] || null;
  }

  appendChild(child) {
    if (!child) return child;
    if (child.parentNode) child.parentNode.removeChild(child);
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
    if (this.parentNode) this.parentNode.removeChild(this);
  }

  setAttribute(name, val) {
    this.attributes[name] = String(val);
    if (name === 'class') this.className = val;
  }

  addEventListener(type, fn) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(fn);
  }

  dispatchEvent(type, ev = {}) {
    const list = this.listeners.get(type) || [];
    for (const fn of list) {
      fn(Object.assign({ type, target: this, preventDefault() {} }, ev));
    }
  }

  querySelectorAll(selector) {
    const res = [];
    const cls = selector.startsWith('.') ? selector.slice(1) : null;
    const walk = (node) => {
      for (const c of node.children) {
        if (cls && c.classList.contains(cls)) res.push(c);
        walk(c);
      }
    };
    walk(this);
    return res;
  }
}

function createViewerSandbox({ search = '' } = {}) {
  const stage = new MockElement('div');
  stage.id = 'viewer-stage';
  const body = new MockElement('body');
  const elements = new Map([['viewer-stage', stage]]);

  const storage = new Map();
  const localStorage = {
    getItem: (k) => (storage.has(k) ? storage.get(k) : null),
    setItem: (k, v) => storage.set(k, String(v)),
    removeItem: (k) => storage.delete(k)
  };

  const broadcastMessages = [];
  class MockBroadcastChannel {
    constructor(name) {
      this.name = name;
      this.onmessage = null;
    }
    postMessage(msg) {
      broadcastMessages.push({ channel: this.name, msg });
    }
    close() {}
  }

  const calls = {
    translate: [],
    jimaku: [],
    tts: [],
    feedLog: [],
    authFetch: [],
    fetch: []
  };

  const document = {
    body,
    getElementById: (id) => elements.get(id) || null,
    querySelectorAll: () => [],
    createElement: (tag) => new MockElement(tag),
    createElementNS: (_ns, tag) => new MockElement(tag)
  };

  const windowObj = {
    location: { protocol: 'http:', search, port: '8080' },
    localStorage,
    FeedLog: {
      record: (rec) => {
        calls.feedLog.push(rec);
      }
    }
  };

  const sandbox = {
    console,
    window: windowObj,
    document,
    localStorage,
    URLSearchParams,
    URL,
    AbortSignal: { timeout: () => undefined },
    BroadcastChannel: MockBroadcastChannel,
    setTimeout: () => 0,
    clearTimeout: () => {},
    setInterval: () => 0,
    clearInterval: () => {},
    fetch: async (url, opts) => {
      calls.fetch.push({ url, opts });
      return { ok: true, status: 200, json: async () => ({ users: [] }) };
    },
    authFetch: async (url, opts) => {
      calls.authFetch.push({ url, opts });
      return { ok: true, status: 200, json: async () => ({ ok: true, users: [] }) };
    },
    convertCommentToJapanese: async (text) => {
      calls.translate.push(text);
      if (/[a-zA-Z]/.test(text)) {
        return { text: `訳:${text}`, isTranslated: true, lang: 'EN' };
      }
      return { text, isTranslated: false, lang: 'JA' };
    },
    notifyForeignCommentToJimakuChan: (lang) => {
      calls.jimaku.push(lang);
    },
    enqueueTts: (speech) => {
      calls.tts.push(speech);
    },
    sanitizeUsernameForSpeech: (name) => String(name || '匿名'),
    FeedLog: windowObj.FeedLog
  };
  windowObj.window = windowObj;

  const ctx = vm.createContext(sandbox);
  const stateSrc = fs.readFileSync(path.join(JS_DIR, 'state-settings.js'), 'utf8');
  const rendererSrc = fs.readFileSync(path.join(JS_DIR, 'feed-renderer.js'), 'utf8');
  vm.runInContext(stateSrc, ctx, { filename: 'state-settings.js' });
  vm.runInContext(rendererSrc, ctx, { filename: 'feed-renderer.js' });

  // refreshUserLedger の初期発火分をクリアしてテスト開始をクリーンにする
  calls.authFetch.length = 0;
  calls.fetch.length = 0;

  const getSettings = () => vm.runInContext('settings', ctx);
  const getViewerMode = () => ctx.window.VIEWER_MODE;

  return { ctx, stage, calls, storage, broadcastMessages, getSettings, getViewerMode };
}

function createSettingsSandbox() {
  const ids = [
    'sel-theme', 'chk-hide-emote-only', 'chk-tts-enabled', 'chk-translate-enabled',
    'sel-speaker', 'rng-speed', 'lbl-speed', 'rng-volume', 'lbl-volume',
    'chk-read-user', 'chk-read-alerts', 'hud-log'
  ];
  const elements = new Map();
  for (const id of ids) {
    const tag = id.startsWith('sel-') ? 'select' : (id.startsWith('chk-') || id.startsWith('rng-') ? 'input' : 'div');
    const el = new MockElement(tag);
    el.id = id;
    if (id === 'sel-theme') el.value = 'default';
    if (id === 'sel-speaker') el.value = '3';
    if (id === 'rng-speed') el.value = '1.05';
    if (id === 'rng-volume') el.value = '1.0';
    if (id === 'chk-tts-enabled' || id === 'chk-translate-enabled' || id === 'chk-read-alerts') {
      el.checked = true;
    }
    elements.set(id, el);
  }

  const storage = new Map();
  const localStorage = {
    getItem: (k) => (storage.has(k) ? storage.get(k) : null),
    setItem: (k, v) => storage.set(k, String(v)),
    removeItem: (k) => storage.delete(k)
  };

  const broadcastMessages = [];
  class MockBroadcastChannel {
    constructor(name) {
      this.name = name;
      this.onmessage = null;
    }
    postMessage(msg) {
      broadcastMessages.push({ channel: this.name, msg });
    }
    close() {}
  }

  const savedRequests = [];
  const document = {
    body: new MockElement('body'),
    activeElement: null,
    getElementById: (id) => elements.get(id) || null,
    querySelectorAll: () => [],
    createElement: (tag) => new MockElement(tag)
  };

  const windowObj = {
    location: { protocol: 'http:', search: '', port: '8080' },
    localStorage,
    open: () => null
  };

  const sandbox = {
    console,
    window: windowObj,
    document,
    localStorage,
    URLSearchParams,
    URL,
    BroadcastChannel: MockBroadcastChannel,
    setTimeout: () => 0,
    clearTimeout: () => {},
    setInterval: () => 0,
    clearInterval: () => {},
    fetch: async () => ({ ok: true, status: 200, json: async () => ({}) }),
    authFetch: async (url, opts) => {
      savedRequests.push({ url, opts });
      return { ok: true, status: 200, json: async () => ({ status: 'ok' }) };
    }
  };
  windowObj.window = windowObj;

  const ctx = vm.createContext(sandbox);
  const src = fs.readFileSync(path.join(JS_DIR, 'settings.js'), 'utf8');
  vm.runInContext(src, ctx, { filename: 'settings.js' });
  savedRequests.length = 0;

  return { ctx, elements, storage, broadcastMessages, savedRequests };
}

test('isEmoteOnlyComment: プラットフォーム別フラグメントと境界条件を正しく判定する', () => {
  const { ctx } = createViewerSandbox();
  const isEmoteOnly = ctx.isEmoteOnlyComment;

  // Twitch IRC 単一スタンプ
  assert.equal(
    isEmoteOnly([{ type: 'emote', emoteId: '25', text: 'Kappa' }]),
    true
  );
  // Twitch IRC 複数スタンプ＋半角/全角空白混在
  assert.equal(
    isEmoteOnly([
      { type: 'emote', emoteId: '25', text: 'Kappa' },
      { type: 'text', text: ' \u3000\t ' },
      { type: 'emote', emoteId: '425618', text: 'LUL' }
    ]),
    true
  );
  // YouTube カスタム絵文字のみ (emoteUrl)
  assert.equal(
    isEmoteOnly([
      { type: 'emote', emoteUrl: 'https://yt3.ggpht.com/custom-emoji.png', text: ':ytcustom:' }
    ]),
    true
  );
  // テキスト＋スタンプ混在は対象外
  assert.equal(
    isEmoteOnly([
      { type: 'text', text: 'ナイス ' },
      { type: 'emote', emoteId: '25', text: 'Kappa' }
    ]),
    false
  );
  // Unicode 標準絵文字のみは type: 'text' のため対象外
  assert.equal(
    isEmoteOnly([{ type: 'text', text: '😀🔥' }]),
    false
  );
  // TwitCasting の通常テキストは対象外
  assert.equal(
    isEmoteOnly([{ type: 'text', text: 'こんにちは' }]),
    false
  );
  // 描画不能な emote のみ（URL不正・emoteIdなし）は安全側 false
  assert.equal(
    isEmoteOnly([{ type: 'emote', emoteUrl: 'javascript:alert(1)', text: ':bad:' }]),
    false
  );
  assert.equal(
    isEmoteOnly([{ type: 'emote', text: ':missing:' }]),
    false
  );
  // 空配列・非配列・空白テキストのみは false
  assert.equal(isEmoteOnly([]), false);
  assert.equal(isEmoteOnly(null), false);
  assert.equal(isEmoteOnly([{ type: 'text', text: '   ' }]), false);
});

test('state-settings.js: 既定OFF・配信者モードゲート・厳密bool正規化(T3)', () => {
  const normal = createViewerSandbox();
  assert.equal(normal.getViewerMode().allowHideEmoteOnly, true);
  assert.equal(normal.getSettings().hide_emote_only, false);

  // 非 bool 値はすべて安全側 false
  normal.ctx.applySettingsToUI({ hide_emote_only: 'false' }, false);
  assert.equal(normal.getSettings().hide_emote_only, false);
  normal.ctx.applySettingsToUI({ hide_emote_only: 'true' }, false);
  assert.equal(normal.getSettings().hide_emote_only, false);
  normal.ctx.applySettingsToUI({ hide_emote_only: 1 }, false);
  assert.equal(normal.getSettings().hide_emote_only, false);
  normal.ctx.applySettingsToUI({ hide_emote_only: null }, false);
  assert.equal(normal.getSettings().hide_emote_only, false);

  // 厳密 true で有効化、部分更新でも維持
  normal.ctx.applySettingsToUI({ hide_emote_only: true }, false);
  assert.equal(normal.getSettings().hide_emote_only, true);
  normal.ctx.applySettingsToUI({ theme: 'comic' }, false);
  assert.equal(normal.getSettings().hide_emote_only, true);

  // 配信者モードでは allowHideEmoteOnly === false
  const streamer = createViewerSandbox({ search: '?mode=streamer' });
  assert.equal(streamer.getViewerMode().isStreamer, true);
  assert.equal(streamer.getViewerMode().allowHideEmoteOnly, false);
});

test('processIncomingChatInternal: 既定OFF時はスタンプのみコメントも現行どおり表示・翻訳・TTS・履歴記録される', async () => {
  const { ctx, stage, calls, getSettings } = createViewerSandbox();
  assert.equal(getSettings().hide_emote_only, false);

  await ctx.processIncomingChatInternal({
    platform: 'twitch',
    messageId: 'tw-off-1',
    userLogin: 'alice',
    userName: 'Alice',
    fragments: [{ type: 'emote', emoteId: '25', text: 'Kappa' }],
    rawText: 'Kappa'
  });

  assert.equal(stage.children.length, 1);
  assert.equal(calls.feedLog.length, 1);
  assert.equal(calls.feedLog[0].text, 'Kappa');
  assert.equal(calls.translate.length, 1);
  assert.equal(calls.tts.length, 1);
  assert.equal(calls.authFetch.filter((c) => c.url.includes('/users/visit')).length, 1);
});

test('processIncomingChatInternal: トグルON時はTwitch IRC/EventSub・YouTubeカスタム絵文字のみを非表示にし、翻訳・字幕・TTSを止めて履歴・重複排除・台帳を維持する', async () => {
  const { ctx, stage, calls } = createViewerSandbox();
  ctx.applySettingsToUI({ hide_emote_only: true }, false);

  // 1. Twitch IRC: 複数スタンプ＋空白混在（rawTextありの既存フォールバック罠を踏むケース）
  await ctx.processIncomingChatInternal({
    platform: 'twitch',
    messageId: 'tw-irc-emote-1',
    userLogin: 'viewer1',
    userName: 'Viewer1',
    fragments: [
      { type: 'emote', emoteId: '25', text: 'Kappa' },
      { type: 'text', text: ' ' },
      { type: 'emote', emoteId: '425618', text: 'LUL' }
    ],
    rawText: 'Kappa LUL'
  });

  // 2. 同一 messageId の重複再送（EventSub 重複受信想定）→ markProcessed で早期 return され FeedLog も二重記録されない
  await ctx.processIncomingChatInternal({
    platform: 'twitch',
    messageId: 'tw-irc-emote-1',
    userLogin: 'viewer1',
    userName: 'Viewer1',
    fragments: [{ type: 'emote', emoteId: '25', text: 'Kappa' }],
    rawText: 'Kappa'
  });

  // 3. Twitch EventSub スタンプのみ
  await ctx.processIncomingChatInternal({
    platform: 'twitch',
    messageId: 'tw-es-emote-2',
    userLogin: 'viewer2',
    userName: 'Viewer2',
    fragments: [{ type: 'emote', emoteId: '305954156', text: 'PogChamp' }],
    rawText: 'PogChamp'
  });

  // 4. YouTube カスタム絵文字のみ (rawText: '')
  await ctx.processIncomingChatInternal({
    platform: 'youtube',
    messageId: 'yt-emote-3',
    authorChannelId: 'UC_YT_1',
    userName: 'YTFan',
    fragments: [{ type: 'emote', emoteUrl: 'https://yt3.ggpht.com/e1.png', text: ':yt1:' }],
    rawText: ''
  });

  // DOM 描画・翻訳・字幕連動・TTS・Twitchアバター取得は一切実行されない
  assert.equal(stage.children.length, 0);
  assert.equal(calls.translate.length, 0);
  assert.equal(calls.jimaku.length, 0);
  assert.equal(calls.tts.length, 0);
  assert.equal(calls.authFetch.filter((c) => c.url.includes('/api/twitch/avatar')).length, 0);

  // 重複排除・ユーザー台帳・FeedLog 履歴は維持（重複の 2 件目はスキップされ計 3 件）
  assert.equal(calls.feedLog.length, 3);
  assert.deepEqual(
    calls.feedLog.map((r) => r.id),
    ['tw-irc-emote-1', 'tw-es-emote-2', 'yt-emote-3']
  );
  assert.equal(calls.feedLog[0].text, 'Kappa LUL');
  assert.equal(calls.feedLog[2].text, '');
  assert.equal(calls.authFetch.filter((c) => c.url.includes('/users/visit')).length, 3);
});

test('processIncomingChatInternal / handleIncomingAlert: トグルON時でもテキスト混在・Unicode絵文字・TwitCasting・アラートは通常表示される', async () => {
  const { ctx, stage, calls } = createViewerSandbox();
  ctx.applySettingsToUI({ hide_emote_only: true }, false);

  // テキスト＋スタンプ混在
  await ctx.processIncomingChatInternal({
    platform: 'twitch',
    messageId: 'tw-mix-1',
    userLogin: 'u1',
    userName: 'U1',
    fragments: [
      { type: 'text', text: 'すごい！ ' },
      { type: 'emote', emoteId: '25', text: 'Kappa' }
    ],
    rawText: 'すごい！ Kappa'
  });

  // Unicode 標準絵文字のみ
  await ctx.processIncomingChatInternal({
    platform: 'youtube',
    messageId: 'yt-unicode-2',
    authorChannelId: 'UC_2',
    userName: 'U2',
    fragments: [{ type: 'text', text: '👏🔥' }],
    rawText: '👏🔥'
  });

  // TwitCasting コメント
  await ctx.processIncomingChatInternal({
    platform: 'twitcasting',
    messageId: 'tc-3',
    movieId: 'mv-1',
    userId: 'c:u3',
    userName: 'U3',
    fragments: [{ type: 'text', text: 'こんにちは' }],
    rawText: 'こんにちは'
  });

  // アラート (handleIncomingAlert)
  await ctx.handleIncomingAlert({
    platform: 'twitch',
    alertId: 'al-4',
    kind: 'follow',
    typeLabel: 'フォロー',
    titleText: 'U4 さんがフォローしました',
    userName: 'U4'
  });

  assert.equal(stage.children.length, 4);
  assert.equal(calls.translate.length, 3);
  assert.equal(calls.tts.length, 4);
  assert.equal(calls.feedLog.length, 4);
  assert.equal(calls.feedLog[2].movie_id, 'mv-1');
});

test('processIncomingChatInternal: 配信者モード (?mode=streamer) ではトグルONでもスタンプのみコメントが表示される', async () => {
  const { ctx, stage, getSettings } = createViewerSandbox({ search: '?mode=streamer' });
  ctx.applySettingsToUI({ hide_emote_only: true }, false);
  assert.equal(getSettings().hide_emote_only, true);

  await ctx.processIncomingChatInternal({
    platform: 'twitch',
    messageId: 'streamer-emote-1',
    userLogin: 'viewer1',
    userName: 'Viewer1',
    fragments: [{ type: 'emote', emoteId: '25', text: 'Kappa' }],
    rawText: 'Kappa'
  });

  assert.equal(stage.children.length, 1);
  assert.ok(stage.children[0].classList.contains('streamer-comment-card'));
});

test('settings.js: #chk-hide-emote-only の既定OFF・厳密bool正規化(T3)・同期保存', async () => {
  const { ctx, elements, storage, broadcastMessages, savedRequests } = createSettingsSandbox();
  const chk = elements.get('chk-hide-emote-only');

  assert.equal(chk.checked, false);

  // 非 bool 値は false に正規化
  ctx.applySettingsToForm({ hide_emote_only: 'false' });
  assert.equal(chk.checked, false);
  ctx.applySettingsToForm({ hide_emote_only: 1 });
  assert.equal(chk.checked, false);

  // true でチェック ON
  ctx.applySettingsToForm({ hide_emote_only: true });
  assert.equal(chk.checked, true);

  // OFF に戻して change イベントで保存・BroadcastChannel・localStorage 同期を検証
  chk.checked = false;
  chk.dispatchEvent('change');
  await new Promise((r) => setImmediate(r));

  const savedLocal = JSON.parse(storage.get('obs_comment_viewer_settings_v1'));
  assert.equal(savedLocal.hide_emote_only, false);

  const bcUpdate = broadcastMessages.find(
    (m) => m.channel === 'obs_widgets_comment_viewer_v1' && m.msg.type === 'update_settings'
  );
  assert.ok(bcUpdate);
  assert.equal(bcUpdate.msg.settings.hide_emote_only, false);

  const saveReq = savedRequests.find((r) => r.url.includes('/api/twitch/save-config'));
  assert.ok(saveReq);
  const body = JSON.parse(saveReq.opts.body);
  assert.equal(body.viewer_settings.hide_emote_only, false);

  // ON にして change イベントで true が保存される
  savedRequests.length = 0;
  chk.checked = true;
  chk.dispatchEvent('change');
  await new Promise((r) => setImmediate(r));

  const saveReqOn = savedRequests.find((r) => r.url.includes('/api/twitch/save-config'));
  assert.ok(saveReqOn);
  const bodyOn = JSON.parse(saveReqOn.opts.body);
  assert.equal(bodyOn.viewer_settings.hide_emote_only, true);
});

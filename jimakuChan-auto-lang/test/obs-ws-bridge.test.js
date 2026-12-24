'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const CONTENT_JS_PATH = path.resolve(__dirname, '..', 'content.js');
const CONTENT_JS_CODE = fs.readFileSync(CONTENT_JS_PATH, 'utf8');

function expectedObsAuth(password, salt, challenge) {
  const secret = crypto.createHash('sha256').update(password + salt).digest('base64');
  return crypto.createHash('sha256').update(secret + challenge).digest('base64');
}

function flushMicrotasks(rounds = 8) {
  let p = Promise.resolve();
  for (let i = 0; i < rounds; i++) {
    p = p.then(() => {});
  }
  return p;
}

class MockElement {
  constructor(tag) {
    this.tagName = tag.toUpperCase();
    this.id = '';
    this.title = '';
    this.textContent = '';
    this.src = '';
    this.onload = null;
    this.style = { cssText: '', borderColor: '', background: '', boxShadow: '', opacity: '' };
    this.children = [];
    this.listeners = new Map();
  }
  appendChild(child) {
    this.children.push(child);
    return child;
  }
  remove() {}
  addEventListener(type, fn) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(fn);
  }
}

class MockWebSocket {
  constructor(url) {
    if (MockWebSocket.constructorError) {
      throw MockWebSocket.constructorError;
    }
    this.url = url;
    this.readyState = MockWebSocket.OPEN;
    this.sent = [];
    this.closed = false;
    this.listeners = new Map();
    MockWebSocket.instances.push(this);
  }
  addEventListener(type, fn) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(fn);
  }
  send(data) {
    this.sent.push(JSON.parse(data));
  }
  close(code = 1000) {
    if (this.closed) return;
    this.closed = true;
    this.readyState = MockWebSocket.CLOSED;
    if (MockWebSocket.autoEmitCloseOnCloseCall) {
      this.emit('close', { code });
    }
  }
  emit(type, ev = {}) {
    const list = this.listeners.get(type) || [];
    for (const fn of list) {
      fn(ev);
    }
  }
}
MockWebSocket.CONNECTING = 0;
MockWebSocket.OPEN = 1;
MockWebSocket.CLOSING = 2;
MockWebSocket.CLOSED = 3;
MockWebSocket.instances = [];
MockWebSocket.constructorError = null;
MockWebSocket.autoEmitCloseOnCloseCall = false;

function createHarness(options = {}) {
  MockWebSocket.instances = [];
  MockWebSocket.constructorError = null;
  MockWebSocket.autoEmitCloseOnCloseCall = Boolean(options.autoEmitCloseOnCloseCall);

  const timers = [];
  const intervals = [];
  let nextTimerId = 1;
  const warnings = [];
  const infos = [];
  const postedMessages = [];
  const storageListeners = [];
  const elementMap = new Map();

  const body = new MockElement('body');
  const head = new MockElement('head');

  const doc = {
    readyState: 'complete',
    head,
    body,
    documentElement: head,
    createElement(tag) {
      const el = new MockElement(tag);
      return el;
    },
    getElementById(id) {
      return elementMap.get(id) || null;
    },
  };
  const origBodyAppend = body.appendChild.bind(body);
  body.appendChild = (child) => {
    if (child && child.id) elementMap.set(child.id, child);
    return origBodyAppend(child);
  };

  let configHandler = options.configHandler || (() => ({
    ok: true,
    status: 200,
    errorType: null,
    data: { obs_ws_port: 4455, obs_password: 'initial-password', obs_password_configured: true },
  }));
  let langHandler = options.langHandler || (() => ({
    ok: true,
    status: 200,
    errorType: null,
    data: { lang: 'en', remaining_sec: 0, last_foreign_comment_ts: 0 },
  }));
  let digestHandler = options.digestHandler || (async (_alg, bytes) => {
    const hash = crypto.createHash('sha256').update(Buffer.from(bytes)).digest();
    return hash.buffer.slice(hash.byteOffset, hash.byteOffset + hash.byteLength);
  });

  const configCalls = [];
  const chromeMock = {
    runtime: {
      lastError: null,
      getURL: (p) => `chrome-extension://mock-id/${p}`,
      sendMessage(payload, cb) {
        if (payload && payload.path === '/api/config') {
          configCalls.push(payload);
          const result = configHandler(configCalls.length);
          if (result && typeof result.then === 'function') {
            result.then((resolved) => cb(resolved));
            return;
          }
          cb(result);
          return;
        }
        if (payload && payload.path === '/api/subtitle/lang') {
          cb(langHandler(payload));
          return;
        }
        cb({ ok: false, status: 404, errorType: 'not_found', data: null });
      },
    },
    storage: {
      onChanged: {
        addListener(fn) {
          storageListeners.push(fn);
        },
      },
    },
  };

  const sandbox = {
    console: {
      warn: (...args) => warnings.push(args),
      info: (...args) => infos.push(args),
      log: () => {},
      error: () => {},
    },
    Promise,
    Set,
    Map,
    URL,
    TextEncoder,
    Uint8Array,
    Math,
    Date,
    Number,
    String,
    Boolean,
    Object,
    JSON,
    btoa: (str) => Buffer.from(str, 'binary').toString('base64'),
    crypto: {
      subtle: {
        digest: (alg, bytes) => digestHandler(alg, bytes),
      },
    },
    document: doc,
    location: { origin: 'https://sayonari.github.io' },
    chrome: chromeMock,
    WebSocket: MockWebSocket,
    addEventListener: () => {},
    postMessage: (msg, origin) => postedMessages.push({ msg, origin }),
    setTimeout: (fn, ms) => {
      const id = nextTimerId++;
      timers.push({ id, fn, ms, cleared: false });
      return id;
    },
    clearTimeout: (id) => {
      const item = timers.find((t) => t.id === id);
      if (item) item.cleared = true;
    },
    setInterval: (fn, ms) => {
      const id = nextTimerId++;
      intervals.push({ id, fn, ms, cleared: false });
      return id;
    },
    clearInterval: (id) => {
      const item = intervals.find((t) => t.id === id);
      if (item) item.cleared = true;
    },
  };
  sandbox.window = sandbox;
  sandbox.window.top = sandbox;
  sandbox.globalThis = sandbox;

  vm.runInNewContext(CONTENT_JS_CODE, sandbox, { filename: 'jimakuChan-auto-lang/content.js' });

  function getBadge() {
    const el = elementMap.get('obs-widgets-jimaku-badge');
    if (!el) return null;
    return {
      borderColor: el.style.borderColor,
      dotBg: el.children[0] ? el.children[0].style.background : '',
      text: el.children[1] ? el.children[1].textContent : '',
    };
  }

  async function runNextTimer(expectedMs) {
    const idx = timers.findIndex((t) => !t.cleared && (expectedMs === undefined || t.ms === expectedMs));
    assert.notEqual(idx, -1, `expected a pending timer${expectedMs !== undefined ? ` (${expectedMs}ms)` : ''}`);
    const [item] = timers.splice(idx, 1);
    item.fn();
    await flushMicrotasks();
    return item.ms;
  }

  async function triggerStorageChange(changes, areaName = 'local') {
    for (const fn of storageListeners) {
      fn(changes, areaName);
    }
    await flushMicrotasks();
  }

  function tickCountdown() {
    const countdown = intervals.find((t) => !t.cleared && t.ms === 1000);
    assert.ok(countdown, 'expected 1000ms countdown interval');
    countdown.fn();
  }

  return {
    sandbox,
    timers,
    warnings,
    infos,
    postedMessages,
    configCalls,
    getBadge,
    runNextTimer,
    triggerStorageChange,
    tickCountdown,
    setConfigHandler: (fn) => { configHandler = fn; },
    setDigestHandler: (fn) => { digestHandler = fn; },
    get pendingConnectTimers() {
      return timers.filter((t) => !t.cleared && (t.ms === 1500 || t.ms === 5000 || t.ms === 6000));
    },
  };
}

function assertLogsExcludeSecrets(harness, secrets) {
  const dumped = JSON.stringify({ warnings: harness.warnings, infos: harness.infos, badge: harness.getBadge() });
  for (const secret of secrets) {
    assert.equal(dumped.includes(secret), false, `secret leaked in logs or badge: ${secret}`);
  }
}

test('default port 4455 when obs_ws_port is omitted and custom port follow-up on reconnect', async () => {
  let step = 0;
  const h = createHarness({
    configHandler: () => {
      step += 1;
      if (step === 1) {
        return { ok: true, status: 200, errorType: null, data: { obs_password: 'pw1', obs_password_configured: true } };
      }
      if (step === 2) {
        return { ok: true, status: 200, errorType: null, data: { obs_ws_port: 4456, obs_password: 'pw1', obs_password_configured: true } };
      }
      return { ok: true, status: 200, errorType: null, data: { obs_ws_port: 4455, obs_password: 'pw1', obs_password_configured: true } };
    },
  });

  // Initial connect (1500ms timer)
  await h.runNextTimer(1500);
  assert.equal(MockWebSocket.instances.length, 1);
  assert.equal(MockWebSocket.instances[0].url, 'ws://localhost:4455');

  // Non-4009 close (e.g. port changed -> 1006): must refetch and follow 4456
  MockWebSocket.instances[0].emit('close', { code: 1006 });
  h.tickCountdown();
  assert.equal(h.getBadge().text.includes('OBS認証失敗'), false, 'non-4009 close should not show auth error badge');
  await h.runNextTimer(5000);
  assert.equal(MockWebSocket.instances.length, 2);
  assert.equal(MockWebSocket.instances[1].url, 'ws://localhost:4456');

  // Change back to 4455
  MockWebSocket.instances[1].emit('close', { code: 1006 });
  await h.runNextTimer(5000);
  assert.equal(MockWebSocket.instances.length, 3);
  assert.equal(MockWebSocket.instances[2].url, 'ws://localhost:4455');

  // Confirm no spurious language change messages were sent to page_bridge
  const langMsgs = h.postedMessages.filter((p) => p.msg && p.msg.type === 'OBS_WIDGETS_SET_JIMAKU_LANG');
  assert.equal(langMsgs.length, 0);
  assertLogsExcludeSecrets(h, ['pw1']);
});

test('close 4009 clears cached password, shows OBS認証失敗 badge, suppresses spam, and recovers on op===2', async () => {
  const secretOld = 'SuperSecretOldPassword!987';
  const secretNew = 'SuperSecretNewPassword!654';
  let currentPass = secretOld;
  const h = createHarness({
    configHandler: () => ({
      ok: true,
      status: 200,
      errorType: null,
      data: { obs_ws_port: 4455, obs_password: currentPass, obs_password_configured: true },
    }),
  });

  await h.runNextTimer(1500);
  const ws1 = MockWebSocket.instances[0];
  ws1.emit('message', {
    data: JSON.stringify({ op: 0, d: { authentication: { salt: 'salt1', challenge: 'chal1' } } }),
  });
  await flushMicrotasks();
  assert.equal(ws1.sent.length, 1);
  assert.equal(ws1.sent[0].d.authentication, expectedObsAuth(secretOld, 'salt1', 'chal1'));

  // Auth failure 4009 #1
  ws1.emit('close', { code: 4009 });
  assert.equal(h.getBadge().text.includes('OBS認証失敗'), true);
  assert.equal(h.getBadge().borderColor, '#f59e0b');
  assert.equal(h.getBadge().dotBg, '#f59e0b');
  assert.equal(h.warnings.length, 1);
  assert.equal(JSON.stringify(h.warnings[0]).includes('4009'), true);
  assert.equal(JSON.stringify(h.warnings[0]).includes('4455'), true);

  // Auth failure 4009 #2 on retry: warning must be suppressed (no spam)
  await h.runNextTimer(5000);
  const ws2 = MockWebSocket.instances[1];
  ws2.emit('close', { code: 4009 });
  assert.equal(h.warnings.length, 1, 'repeated identical 4009 must not spam console.warn');

  // Password updated on server; reconnect must refetch and authenticate with secretNew
  currentPass = secretNew;
  await h.runNextTimer(5000);
  const ws3 = MockWebSocket.instances[2];
  ws3.emit('message', {
    data: JSON.stringify({ op: 0, d: { authentication: { salt: 'salt2', challenge: 'chal2' } } }),
  });
  await flushMicrotasks();
  assert.equal(ws3.sent.length, 1);
  assert.equal(ws3.sent[0].d.authentication, expectedObsAuth(secretNew, 'salt2', 'chal2'));

  // Identified -> clears badge and emits recovery console.info
  ws3.emit('message', { data: JSON.stringify({ op: 2, d: { negotiatedRpcVersion: 1 } }) });
  assert.equal(h.getBadge().text.includes('OBS認証失敗'), false);
  assert.equal(h.infos.length, 1);

  // Future 4009 after recovery should warn again (dedupe reset)
  ws3.emit('close', { code: 4009 });
  assert.equal(h.warnings.length, 2);
  assertLogsExcludeSecrets(h, [secretOld, secretNew]);
});

test('password transitions: enabled -> disabled -> enabled', async () => {
  let cfg = { obs_ws_port: 4455, obs_password: 'secret-enabled', obs_password_configured: true };
  const h = createHarness({
    configHandler: () => ({ ok: true, status: 200, errorType: null, data: cfg }),
  });

  await h.runNextTimer(1500);
  const ws1 = MockWebSocket.instances[0];
  ws1.emit('message', {
    data: JSON.stringify({ op: 0, d: { authentication: { salt: 's1', challenge: 'c1' } } }),
  });
  await flushMicrotasks();
  assert.equal(ws1.sent[0].d.authentication, expectedObsAuth('secret-enabled', 's1', 'c1'));

  // Disable OBS auth
  cfg = { obs_ws_port: 4455, obs_password: '', obs_password_configured: false };
  ws1.emit('close', { code: 1006 });
  await h.runNextTimer(5000);
  const ws2 = MockWebSocket.instances[1];
  h.tickCountdown();
  assert.equal(h.getBadge().text.includes('要トークン設定'), false);
  ws2.emit('message', { data: JSON.stringify({ op: 0, d: {} }) });
  await flushMicrotasks();
  assert.equal(ws2.sent.length, 1);
  assert.equal(ws2.sent[0].d.authentication, undefined);
  ws2.emit('message', { data: JSON.stringify({ op: 2, d: {} }) });

  // Re-enable OBS auth
  cfg = { obs_ws_port: 4455, obs_password: 'secret-re-enabled', obs_password_configured: true };
  ws2.emit('close', { code: 1006 });
  await h.runNextTimer(5000);
  const ws3 = MockWebSocket.instances[2];
  ws3.emit('message', {
    data: JSON.stringify({ op: 0, d: { authentication: { salt: 's2', challenge: 'c2' } } }),
  });
  await flushMicrotasks();
  assert.equal(ws3.sent[0].d.authentication, expectedObsAuth('secret-re-enabled', 's2', 'c2'));
  assertLogsExcludeSecrets(h, ['secret-enabled', 'secret-re-enabled']);
});

test('T2: /api/config failure and redacted 200 preserve cached port/password and separate badge hints', async () => {
  const validPass = 'CachedValidPassword!123';
  let resp = {
    ok: true,
    status: 200,
    errorType: null,
    data: { obs_ws_port: 4457, obs_password: validPass, obs_password_configured: true },
  };
  const h = createHarness({ configHandler: () => resp });

  // Establish valid cached port (4457) and password
  await h.runNextTimer(1500);
  assert.equal(MockWebSocket.instances[0].url, 'ws://localhost:4457');

  // Network/500 failure -> keep cached port 4457 & validPass
  resp = { ok: false, status: 500, errorType: 'http_error', data: null };
  MockWebSocket.instances[0].emit('close', { code: 1006 });
  await h.runNextTimer(5000);
  const ws2 = MockWebSocket.instances[1];
  assert.equal(ws2.url, 'ws://localhost:4457');
  ws2.emit('message', {
    data: JSON.stringify({ op: 0, d: { authentication: { salt: 'sa', challenge: 'ch' } } }),
  });
  await flushMicrotasks();
  assert.equal(ws2.sent[0].d.authentication, expectedObsAuth(validPass, 'sa', 'ch'));

  // Redacted HTTP 200 (obs_password === "" && obs_password_configured === true)
  // Must NOT overwrite cached port/password, and MUST set authErrorHint ('要トークン設定')
  resp = {
    ok: true,
    status: 200,
    errorType: null,
    data: { obs_ws_port: 5555, obs_password: '', obs_password_configured: true },
  };
  ws2.emit('close', { code: 1006 });
  await h.runNextTimer(5000);
  const ws3 = MockWebSocket.instances[2];
  assert.equal(ws3.url, 'ws://localhost:4457', 'redacted response must not overwrite cached port');
  assert.equal(h.getBadge().text.includes('要トークン設定'), true);
  ws3.emit('message', {
    data: JSON.stringify({ op: 0, d: { authentication: { salt: 'sa2', challenge: 'ch2' } } }),
  });
  await flushMicrotasks();
  assert.equal(ws3.sent[0].d.authentication, expectedObsAuth(validPass, 'sa2', 'ch2'));

  // ST-3: op === 2 must NOT clear HTTP API authErrorHint ('要トークン設定')
  ws3.emit('message', { data: JSON.stringify({ op: 2, d: {} }) });
  assert.equal(h.getBadge().text.includes('要トークン設定'), true);

  // Close 4009 clears password and sets obsWsErrorHint, but authErrorHint stays higher priority
  ws3.emit('close', { code: 4009 });
  assert.equal(h.getBadge().text.includes('要トークン設定'), true);

  // Transient config failure AFTER 4009 must keep cleared password (empty), not resurrect old password
  resp = { ok: false, status: 0, errorType: 'network_error', data: null };
  await h.runNextTimer(5000);
  const ws4 = MockWebSocket.instances[3];
  ws4.emit('message', {
    data: JSON.stringify({ op: 0, d: { authentication: { salt: 'sa3', challenge: 'ch3' } } }),
  });
  await flushMicrotasks();
  assert.equal(ws4.sent[0].d.authentication, expectedObsAuth('', 'sa3', 'ch3'));

  // Fixing token restores /api/config -> clears authErrorHint, but OBS認証失敗 stays until op === 2
  resp = {
    ok: true,
    status: 200,
    errorType: null,
    data: { obs_ws_port: 4457, obs_password: 'FixedPassword!999', obs_password_configured: true },
  };
  ws4.emit('close', { code: 1006 });
  await h.runNextTimer(5000);
  const ws5 = MockWebSocket.instances[4];
  assert.equal(h.getBadge().text.includes('要トークン設定'), false);
  assert.equal(h.getBadge().text.includes('OBS認証失敗'), true);
  ws5.emit('message', { data: JSON.stringify({ op: 2, d: {} }) });
  assert.equal(h.getBadge().text.includes('OBS認証失敗'), false);
  assertLogsExcludeSecrets(h, [validPass, 'FixedPassword!999']);
});

test('T3 / ST-2: invalid obs_ws_port values are rejected without leaking raw value and recover later', async () => {
  const badPorts = ['4456', 0, 65536, 4455.5, null, true, Number.NaN, ''];
  let badIdx = 0;
  const h = createHarness({
    configHandler: () => {
      if (badIdx < badPorts.length) {
        return {
          ok: true,
          status: 200,
          errorType: null,
          data: { obs_ws_port: badPorts[badIdx++], obs_password: 'pw', obs_password_configured: true },
        };
      }
      return {
        ok: true,
        status: 200,
        errorType: null,
        data: { obs_ws_port: 4460, obs_password: 'pw', obs_password_configured: true },
      };
    },
  });

  await h.runNextTimer(1500);
  assert.equal(MockWebSocket.instances[0].url, 'ws://localhost:4455');

  for (let i = 1; i < badPorts.length; i++) {
    MockWebSocket.instances[i - 1].emit('close', { code: 1006 });
    await h.runNextTimer(5000);
    assert.equal(MockWebSocket.instances[i].url, 'ws://localhost:4455');
  }

  // Verify raw invalid string value is not echoed in warn logs
  const warnText = JSON.stringify(h.warnings);
  assert.equal(warnText.includes('4456'), false);

  // Recovery to valid port
  MockWebSocket.instances[badPorts.length - 1].emit('close', { code: 1006 });
  await h.runNextTimer(5000);
  assert.equal(MockWebSocket.instances[badPorts.length].url, 'ws://localhost:4460');
});

test('T1 / ST-3: epoch guard drops stale connectDedicatedObsBridge and stale op===0 await results', async () => {
  const resolvers = [];
  const h = createHarness({
    configHandler: () => new Promise((resolve) => {
      resolvers.push(resolve);
    }),
  });

  // First connect starts and awaits /api/config
  const initTimer = h.timers.find((t) => !t.cleared && t.ms === 1500);
  assert.ok(initTimer);
  initTimer.cleared = true;
  initTimer.fn();
  assert.equal(resolvers.length, 1);

  // storage.onChanged triggers a second overlapping connect before first resolves
  await h.triggerStorageChange({ apiToken: { oldValue: 'old-tok', newValue: 'new-tok' } });
  assert.equal(resolvers.length, 2);

  // Resolve newer call first
  resolvers[1]({
    ok: true,
    status: 200,
    errorType: null,
    data: { obs_ws_port: 4462, obs_password: 'new-pw', obs_password_configured: true },
  });
  await flushMicrotasks();
  assert.equal(MockWebSocket.instances.length, 1);
  assert.equal(MockWebSocket.instances[0].url, 'ws://localhost:4462');

  // Now resolve older stale call -> must NOT close or replace newer socket or overwrite cached port/password
  resolvers[0]({
    ok: true,
    status: 200,
    errorType: null,
    data: { obs_ws_port: 4455, obs_password: 'stale-pw', obs_password_configured: true },
  });
  await flushMicrotasks();
  assert.equal(MockWebSocket.instances.length, 1);
  assert.equal(MockWebSocket.instances[0].closed, false);

  // Reconnect with transient /api/config failure must still use cached 4462 / 'new-pw'
  h.setConfigHandler(() => ({ ok: false, status: 500, errorType: 'http_error', data: null }));
  MockWebSocket.instances[0].emit('close', { code: 1006 });
  await h.runNextTimer(5000);
  assert.equal(MockWebSocket.instances.length, 2);
  const wsCached = MockWebSocket.instances[1];
  assert.equal(wsCached.url, 'ws://localhost:4462', 'stale response must not overwrite cached obsWsPort');
  wsCached.emit('message', {
    data: JSON.stringify({ op: 0, d: { authentication: { salt: 'sc', challenge: 'cc' } } }),
  });
  await flushMicrotasks();
  assert.equal(
    wsCached.sent[0].d.authentication,
    expectedObsAuth('new-pw', 'sc', 'cc'),
    'stale response must not overwrite cached obsWsPass'
  );

  // Stale redacted /api/config response must NOT overwrite authErrorHint or log warnings
  const raceResolvers = [];
  h.setConfigHandler(() => new Promise((resolve) => {
    raceResolvers.push(resolve);
  }));
  const warningsBeforeStaleRedacted = h.warnings.length;
  await h.triggerStorageChange({ apiToken: { oldValue: 'new-tok', newValue: 'tok-3' } });
  assert.equal(raceResolvers.length, 1);
  await h.triggerStorageChange({ apiToken: { oldValue: 'tok-3', newValue: 'tok-4' } });
  assert.equal(raceResolvers.length, 2);
  raceResolvers[1]({
    ok: true,
    status: 200,
    errorType: null,
    data: { obs_ws_port: 4462, obs_password: 'new-pw', obs_password_configured: true },
  });
  await flushMicrotasks();
  assert.equal(h.getBadge().text.includes('要トークン設定'), false);
  raceResolvers[0]({
    ok: true,
    status: 200,
    errorType: null,
    data: { obs_ws_port: 5555, obs_password: '', obs_password_configured: true },
  });
  await flushMicrotasks();
  assert.equal(h.getBadge().text.includes('要トークン設定'), false, 'stale redacted response must not overwrite authErrorHint');
  assert.equal(h.warnings.length, warningsBeforeStaleRedacted, 'stale redacted response must not log warnings');

  // Also test stale op === 0 digest resolution race
  let resolveDigest;
  h.setDigestHandler(() => new Promise((resolve) => { resolveDigest = resolve; }));
  const wsActive = MockWebSocket.instances[MockWebSocket.instances.length - 1];
  wsActive.emit('message', {
    data: JSON.stringify({ op: 0, d: { authentication: { salt: 's', challenge: 'c' } } }),
  });
  await flushMicrotasks();
  assert.ok(resolveDigest);

  // Trigger reconnect while sha256Base64 is still pending
  h.setConfigHandler(() => ({
    ok: true,
    status: 200,
    errorType: null,
    data: { obs_ws_port: 4463, obs_password: 'pw3', obs_password_configured: true },
  }));
  await h.triggerStorageChange({ serverPort: { oldValue: 8080, newValue: 8081 } });
  assert.equal(wsActive.closed, true);

  // Finish the stale digest -> must NOT call send on wsActive
  const fakeBuf = new Uint8Array(32).buffer;
  resolveDigest(fakeBuf);
  await flushMicrotasks();
  assert.equal(wsActive.sent.length, 0);
  assert.equal(MockWebSocket.instances[MockWebSocket.instances.length - 1].url, 'ws://localhost:4463');
});

test('T4: WebSocket constructor error and sha256 failure fall back to reconnect timer without crashing', async () => {
  const h = createHarness({
    autoEmitCloseOnCloseCall: true,
    configHandler: () => ({
      ok: true,
      status: 200,
      errorType: null,
      data: { obs_ws_port: 4455, obs_password: 'pw-err', obs_password_configured: true },
    }),
  });

  // WebSocket constructor throws
  MockWebSocket.constructorError = new Error('boom');
  await h.runNextTimer(1500);
  assert.equal(h.warnings.length, 1);
  assert.equal(h.pendingConnectTimers.length, 1);
  assert.equal(h.pendingConnectTimers[0].ms, 6000);

  // Next retry succeeds creating WS, then crypto.subtle.digest rejects
  MockWebSocket.constructorError = null;
  h.setDigestHandler(() => Promise.reject(new Error('subtle failed')));
  await h.runNextTimer(6000);
  const ws = MockWebSocket.instances[0];
  ws.emit('message', {
    data: JSON.stringify({ op: 0, d: { authentication: { salt: 's', challenge: 'c' } } }),
  });
  await flushMicrotasks();
  assert.equal(ws.closed, true);
  assert.equal(ws.sent.length, 0);
  assert.equal(h.pendingConnectTimers.length, 1);
  assert.equal(h.pendingConnectTimers[0].ms, 5000);
  assertLogsExcludeSecrets(h, ['pw-err']);
});

test('spam suppression: alternating config failure and 4009 close do not spam across retries', async () => {
  let calls = 0;
  const h = createHarness({
    configHandler: () => {
      calls += 1;
      if (calls === 1) {
        return { ok: true, status: 200, errorType: null, data: { obs_ws_port: 4455, obs_password: 'bad', obs_password_configured: true } };
      }
      return { ok: false, status: 0, errorType: 'network_error', data: null };
    },
  });

  await h.runNextTimer(1500);
  MockWebSocket.instances[0].emit('close', { code: 4009 });
  assert.equal(h.warnings.length, 1);

  // Retry 1: config fails + ws closes with 4009
  await h.runNextTimer(5000);
  MockWebSocket.instances[1].emit('close', { code: 4009 });
  assert.equal(h.warnings.length, 2, 'should log config failure once, not repeat 4009');

  // Retry 2 & 3: still config failure + 4009 -> zero extra warnings
  await h.runNextTimer(5000);
  MockWebSocket.instances[2].emit('close', { code: 4009 });
  await h.runNextTimer(5000);
  MockWebSocket.instances[3].emit('close', { code: 4009 });
  assert.equal(h.warnings.length, 2);
});

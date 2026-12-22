'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const KEYBOARD_JS_PATH = path.resolve(__dirname, '../js/keyboard.js');
const KEYBOARD_CODE = fs.readFileSync(KEYBOARD_JS_PATH, 'utf8');
const WORKER_JS_PATH = path.resolve(__dirname, '../js/fade-timer-worker.js');
const WORKER_CODE = fs.readFileSync(WORKER_JS_PATH, 'utf8');
const STORAGE_KEY = 'obs_widgets_kv_bgm_duck_v1';

async function flushMicrotasks(rounds = 8) {
  for (let i = 0; i < rounds; i++) {
    await new Promise((r) => setImmediate(r));
  }
}

function createFadeHarness({
  initialEnv = null,
  initialStorage = null,
  onObsCall = null,
  workerMode = 'absent', // 'absent' | 'mock' | 'throw'
  locationSearch = '',
  visibilityState = 'visible',
} = {}) {
  let fakeNow = 100000;
  let nextTimerId = 1;
  const timers = new Map();
  const workerTimers = new Map();
  let workerTerminatedCount = 0;
  let activeWorkerInstance = null;
  const obsCalls = [];
  const consoleInfos = [];
  const consoleWarns = [];
  const consoleErrors = [];
  const elements = new Map();
  const windowListeners = {};
  const storageMap = new Map(Object.entries(initialStorage || {}));
  let midiInput = null;
  let clientRecord = null;

  function makeEl(id) {
    if (!elements.has(id)) {
      const classes = new Set();
      const listeners = {};
      elements.set(id, {
        id,
        textContent: '',
        className: '',
        style: {},
        dataset: {},
        classList: {
          add(c) { classes.add(c); },
          remove(c) { classes.delete(c); },
          toggle(c) { if (classes.has(c)) classes.delete(c); else classes.add(c); },
          contains(c) { return classes.has(c); },
        },
        appendChild() {},
        addEventListener(ev, fn) { listeners[ev] = fn; },
        _listeners: listeners,
      });
    }
    return elements.get(id);
  }

  const FakeDate = class extends Date {
    constructor(...args) {
      super(...(args.length ? args : [fakeNow]));
    }
    static now() {
      return fakeNow;
    }
  };

  const env = initialEnv ? { ...initialEnv } : {
    OBS_DEFAULT_ADDRESS: 'ws://localhost:4455',
    OBS_DEFAULT_PASSWORD: '',
    OBS_MEDIA_SOURCES: { bgm: 'PrivateBGM', keyboardBgm: '' },
    OBS_AUDIO_SOURCES: { desktop: 'Desktop Audio' },
  };

  const localStorageMock = {
    getItem(k) { return storageMap.has(k) ? storageMap.get(k) : null; },
    setItem(k, v) { storageMap.set(k, String(v)); },
    removeItem(k) { storageMap.delete(k); },
  };

  const sandbox = {
    console: {
      log(...args) { consoleInfos.push(args.join(' ')); },
      info(...args) { consoleInfos.push(args.join(' ')); },
      warn(...args) { consoleWarns.push(args.join(' ')); },
      error(...args) { consoleErrors.push(args.join(' ')); },
    },
    Promise,
    Date: FakeDate,
    Array,
    Math,
    Number,
    Boolean,
    String,
    Object,
    JSON,
    location: { protocol: 'http:', host: 'localhost:8080', hostname: 'localhost', search: locationSearch },
    document: {
      visibilityState,
      getElementById: makeEl,
      createElement: () => makeEl(`dyn-${elements.size}`),
    },
    localStorage: localStorageMock,
    navigator: {
      requestMIDIAccess: () => Promise.resolve({
        inputs: new Map([['in-1', (midiInput = { onmidimessage: null })]]),
        onstatechange: null,
      }),
    },
    fetch: () => Promise.resolve({ ok: true }),
    setInterval: () => 999999,
    setTimeout: (fn, ms) => {
      const id = nextTimerId++;
      timers.set(id, { fn, ms });
      return id;
    },
    clearTimeout: (id) => {
      timers.delete(id);
    },
    addEventListener(ev, fn) {
      windowListeners[ev] = fn;
    },
    BroadcastChannel: class {
      postMessage() {}
      close() {}
    },
    OBSWidgetsEnv: env,
    OBSWidgetsClient: {
      createManagedObsClient(opts) {
        const listeners = {};
        const fakeInstance = {
          on(ev, fn) {
            listeners[ev] = fn;
          },
          call(req, args) {
            obsCalls.push({ req, args });
            if (onObsCall) {
              return Promise.resolve().then(() => onObsCall(req, args, obsCalls));
            }
            if (req === 'GetInputVolume') {
              return Promise.resolve({ inputVolumeMul: 0.8, inputVolumeDb: -1.94 });
            }
            return Promise.resolve({});
          },
          reidentify() {
            return Promise.resolve({});
          },
        };
        clientRecord = {
          opts,
          listeners,
          triggerConnected() {
            opts.onConnected(fakeInstance);
          },
          triggerDisconnected(err) {
            opts.onDisconnected(err);
          },
        };
        opts.setupListeners(fakeInstance);
        return { connect() {} };
      },
    },
  };
  if (workerMode === 'mock') {
    sandbox.Worker = class MockWorker {
      constructor(scriptUrl) {
        this.scriptUrl = scriptUrl;
        this.onmessage = null;
        this.onerror = null;
        this.terminated = false;
        activeWorkerInstance = this;
      }
      postMessage(msg) {
        if (this.terminated) throw new Error('worker terminated');
        if (msg && msg.type === 'cancel') {
          workerTimers.clear();
          return;
        }
        if (msg && msg.type === 'sleep') {
          workerTimers.clear();
          const id = nextTimerId++;
          workerTimers.set(id, {
            ms: msg.ms,
            token: msg.token,
            fn: () => {
              if (!this.terminated && typeof this.onmessage === 'function') {
                this.onmessage({ data: { type: 'tick', token: msg.token } });
              }
            },
          });
        }
      }
      terminate() {
        this.terminated = true;
        workerTimers.clear();
        workerTerminatedCount += 1;
      }
    };
  } else if (workerMode === 'throw') {
    sandbox.Worker = class FailingWorker {
      constructor() {
        throw new Error('Worker blocked by CSP');
      }
    };
  }
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;

  vm.runInNewContext(KEYBOARD_CODE, sandbox, { filename: 'KeyboardVisualizer/js/keyboard.js' });

  return {
    env,
    obsCalls,
    consoleInfos,
    consoleWarns,
    consoleErrors,
    elements,
    storageMap,
    getDiag: () => sandbox.__kvBgmFadeDiag,
    getActiveTimerCount: () => timers.size + workerTimers.size,
    getTimeoutTimerCount: () => timers.size,
    getWorkerTimerCount: () => workerTimers.size,
    getWorkerTerminatedCount: () => workerTerminatedCount,
    triggerWorkerError(msg = 'worker crashed') {
      if (activeWorkerInstance && typeof activeWorkerInstance.onerror === 'function') {
        activeWorkerInstance.onerror({ message: msg });
      }
    },
    triggerBeforeUnload() {
      if (typeof windowListeners.beforeunload === 'function') {
        windowListeners.beforeunload();
      }
    },
    async stepTimer(count = 1, overrideAdvanceMs = null) {
      for (let i = 0; i < count; i++) {
        if (workerTimers.size > 0) {
          const entries = Array.from(workerTimers.entries());
          const [id, t] = entries[0];
          workerTimers.delete(id);
          fakeNow += (overrideAdvanceMs !== null ? overrideAdvanceMs : t.ms);
          t.fn();
          await flushMicrotasks();
          continue;
        }
        const entries = Array.from(timers.entries());
        if (entries.length === 0) break;
        const [id, t] = entries[0];
        timers.delete(id);
        fakeNow += (overrideAdvanceMs !== null ? overrideAdvanceMs : t.ms);
        t.fn();
        await flushMicrotasks();
      }
    },
    async drainTimers(maxSteps = 200) {
      let steps = 0;
      while ((timers.size > 0 || workerTimers.size > 0) && steps < maxSteps) {
        await this.stepTimer(1);
        steps++;
      }
      return steps;
    },
    advanceTime(ms) {
      fakeNow += ms;
    },
    connect() {
      clientRecord.triggerConnected();
    },
    disconnect(err) {
      clientRecord.triggerDisconnected(err);
    },
    playNotes(count = 5) {
      assert.ok(midiInput && typeof midiInput.onmidimessage === 'function', 'MIDI handler must be registered');
      for (let i = 0; i < count; i++) {
        midiInput.onmidimessage({ data: [0x90, 60 + i, 100] });
      }
    },
    emitVolumeMeter(peakMul) {
      clientRecord.listeners.InputVolumeMeters({
        inputs: [{ inputName: 'Desktop Audio', inputLevelsMul: [[peakMul]] }],
      });
    },
    pressKey(key) {
      windowListeners.keydown({ key });
    },
    sendRemoteControl(payload) {
      clientRecord.listeners.CustomEvent({ eventData: payload });
    },
  };
}

test('Issue #202: playing 5 notes fades BGM to 0 via SetInputVolume and 5s silence restores exact baseVolumeMul (no filter calls)', async () => {
  const h = createFadeHarness();
  await flushMicrotasks();
  h.connect();
  await flushMicrotasks();

  // 演奏開始 (5打鍵)
  h.playNotes(5);
  await flushMicrotasks();
  await h.drainTimers();

  const filterCalls = h.obsCalls.filter((c) => c.req === 'SetSourceFilterEnabled');
  assert.equal(filterCalls.length, 0, 'SetSourceFilterEnabled must never be called');

  const getVolCalls = h.obsCalls.filter((c) => c.req === 'GetInputVolume');
  assert.equal(getVolCalls.length, 1);
  assert.equal(getVolCalls[0].args.inputName, 'BGM');

  const fadeOutCalls = h.obsCalls.filter((c) => c.req === 'SetInputVolume');
  assert.equal(fadeOutCalls.length, 24, '1200ms / 50ms = 24 steps');
  assert.equal(fadeOutCalls[0].args.inputName, 'BGM');
  assert.ok(fadeOutCalls[0].args.inputVolumeMul < 0.8 && fadeOutCalls[0].args.inputVolumeMul > 0);
  assert.equal(fadeOutCalls[fadeOutCalls.length - 1].args.inputVolumeMul, 0);
  assert.equal(h.elements.get('bgm-info').textContent, '消音中 (演奏中)');
  assert.ok(h.storageMap.has(STORAGE_KEY), 'base volume must be persisted while ducked');

  // 無音5秒検知 -> フェードイン復帰
  h.advanceTime(5000);
  h.emitVolumeMeter(0);
  await flushMicrotasks();
  await h.drainTimers();

  const allSetVol = h.obsCalls.filter((c) => c.req === 'SetInputVolume');
  assert.equal(allSetVol.length, 48);
  assert.equal(allSetVol[allSetVol.length - 1].args.inputVolumeMul, 0.8);
  assert.equal(h.elements.get('bgm-info').textContent, '通常音量 (無音5秒検知)');
  assert.equal(h.storageMap.has(STORAGE_KEY), false, 'storage must be cleared after full recovery');
});

test('Issue #202 (T1/T2/ST-3): S key mid-fade-out cancels old loop and restores exact original baseVolumeMul', async () => {
  const h = createFadeHarness();
  await flushMicrotasks();
  h.connect();
  await flushMicrotasks();

  h.playNotes(5);
  await flushMicrotasks();
  // フェードアウトを半分（10ステップ）だけ進める
  await h.stepTimer(10);

  const beforeSuspend = h.obsCalls.filter((c) => c.req === 'SetInputVolume');
  const midVol = beforeSuspend[beforeSuspend.length - 1].args.inputVolumeMul;
  assert.ok(midVol > 0 && midVol < 0.8);

  // 途中で S キー停止
  h.pressKey('s');
  await flushMicrotasks();
  await h.drainTimers();

  const afterSuspend = h.obsCalls.filter((c) => c.req === 'SetInputVolume');
  // 折り返し後の最初の一歩は midVol 以上で、最終値は厳密に 0.8 へ復帰
  const firstRecoveryVol = afterSuspend[beforeSuspend.length].args.inputVolumeMul;
  assert.ok(firstRecoveryVol >= midVol, `expected recovery start >= ${midVol}, got ${firstRecoveryVol}`);
  assert.equal(afterSuspend[afterSuspend.length - 1].args.inputVolumeMul, 0.8);
  assert.equal(h.storageMap.has(STORAGE_KEY), false);
});

test('Issue #202 (T2/ST-3): mid-fade-in re-playing preserves original baseVolumeMul without re-calling GetInputVolume', async () => {
  const h = createFadeHarness();
  await flushMicrotasks();
  h.connect();
  await flushMicrotasks();

  // 初回フェードアウト完了
  h.playNotes(5);
  await flushMicrotasks();
  await h.drainTimers();

  // 無音5秒でフェードイン開始し、途中（8ステップ）で止める
  h.advanceTime(5000);
  h.emitVolumeMeter(0);
  await flushMicrotasks();
  await h.stepTimer(8);

  const setCallsMidIn = h.obsCalls.filter((c) => c.req === 'SetInputVolume');
  const midInVol = setCallsMidIn[setCallsMidIn.length - 1].args.inputVolumeMul;
  assert.ok(midInVol > 0 && midInVol < 0.8);

  // フェードイン途中に再演奏（5打鍵）
  h.playNotes(5);
  await flushMicrotasks();
  await h.drainTimers();

  // GetInputVolume は初回1回のみ（途中音量で上書きされていない）
  const getVolCalls = h.obsCalls.filter((c) => c.req === 'GetInputVolume');
  assert.equal(getVolCalls.length, 1);

  const afterReDuck = h.obsCalls.filter((c) => c.req === 'SetInputVolume');
  assert.equal(afterReDuck[afterReDuck.length - 1].args.inputVolumeMul, 0);

  // 再度無音5秒で元の 0.8 へ正確に復帰
  h.advanceTime(5000);
  h.emitVolumeMeter(0);
  await flushMicrotasks();
  await h.drainTimers();

  const finalCalls = h.obsCalls.filter((c) => c.req === 'SetInputVolume');
  assert.equal(finalCalls[finalCalls.length - 1].args.inputVolumeMul, 0.8);
});

test('Issue #202 (T2/T6): GetInputVolume failure (600 ResourceNotFound & 207 NotReady) has no side effects and updates UI status', async () => {
  let errToThrow = Object.assign(new Error('No source was found by the name of `MissingBGM`.'), { code: 600 });
  const h = createFadeHarness({
    initialEnv: {
      OBS_DEFAULT_ADDRESS: 'ws://localhost:4455',
      OBS_DEFAULT_PASSWORD: '',
      OBS_MEDIA_SOURCES: { keyboardBgm: 'MissingBGM' },
      OBS_AUDIO_SOURCES: { desktop: 'Desktop Audio' },
    },
    onObsCall(req) {
      if (req === 'GetInputVolume') {
        throw errToThrow;
      }
      return {};
    },
  });
  await flushMicrotasks();
  h.connect();
  await flushMicrotasks();

  h.playNotes(5);
  await flushMicrotasks();

  assert.equal(h.obsCalls.filter((c) => c.req === 'SetInputVolume').length, 0);
  assert.equal(h.storageMap.has(STORAGE_KEY), false);
  assert.ok(h.elements.get('bgm-info').textContent.includes('ソース未検出'));
  assert.ok(h.consoleWarns.some((w) => w.includes('MissingBGM')));

  // 一時エラー (207 NotReady) も分類表示されること
  errToThrow = Object.assign(new Error('OBS is not ready'), { code: 207 });
  h.playNotes(5);
  await flushMicrotasks();
  assert.equal(h.obsCalls.filter((c) => c.req === 'SetInputVolume').length, 0);
  assert.ok(h.elements.get('bgm-info').textContent.includes('一時エラー'));
});

test('Issue #202 (T5/ST-1): disconnect cancels active fade timer immediately and reconnect restores baseVolumeMul', async () => {
  const h = createFadeHarness();
  await flushMicrotasks();
  h.connect();
  await flushMicrotasks();

  h.playNotes(5);
  await flushMicrotasks();
  await h.stepTimer(5);
  assert.equal(h.getActiveTimerCount(), 1);

  const countBeforeDisconnect = h.obsCalls.filter((c) => c.req === 'SetInputVolume').length;
  h.disconnect(new Error('socket closed'));
  assert.equal(h.getActiveTimerCount(), 0, 'disconnect must clear active fade timer');
  await flushMicrotasks();
  assert.equal(h.obsCalls.filter((c) => c.req === 'SetInputVolume').length, countBeforeDisconnect);

  // 再接続で基準音量 0.8 へ復帰
  h.connect();
  await flushMicrotasks();
  const setCalls = h.obsCalls.filter((c) => c.req === 'SetInputVolume');
  assert.equal(setCalls.length, countBeforeDisconnect + 1);
  assert.equal(setCalls[setCalls.length - 1].args.inputName, 'BGM');
  assert.equal(setCalls[setCalls.length - 1].args.inputVolumeMul, 0.8);
  assert.equal(h.storageMap.has(STORAGE_KEY), false);
});

test('Issue #202 (T4/ST-2): corrupt localStorage entry is safely discarded on connect without throwing', async () => {
  const h = createFadeHarness({
    initialStorage: { [STORAGE_KEY]: '{not-valid-json' },
  });
  await flushMicrotasks();
  h.connect();
  await flushMicrotasks();

  assert.equal(h.storageMap.has(STORAGE_KEY), false, 'corrupt entry must be discarded');
  assert.equal(h.obsCalls.filter((c) => c.req === 'SetInputVolume').length, 0);

  // そのまま通常ダッキング可能であること
  h.playNotes(5);
  await flushMicrotasks();
  await h.drainTimers();
  const setCalls = h.obsCalls.filter((c) => c.req === 'SetInputVolume');
  assert.equal(setCalls[setCalls.length - 1].args.inputVolumeMul, 0);
});

test('Issue #202 (T5): valid persisted duck state from prior reload is restored on connect', async () => {
  const h = createFadeHarness({
    initialStorage: {
      [STORAGE_KEY]: JSON.stringify({ sourceName: 'SavedBGM', baseVolumeMul: 0.65, updatedAt: 99999 }),
    },
  });
  await flushMicrotasks();
  h.connect();
  await flushMicrotasks();

  const setCalls = h.obsCalls.filter((c) => c.req === 'SetInputVolume');
  assert.equal(setCalls.length, 1);
  assert.equal(setCalls[0].args.inputName, 'SavedBGM');
  assert.equal(setCalls[0].args.inputVolumeMul, 0.65);
  assert.equal(h.storageMap.has(STORAGE_KEY), false);
});

test('Issue #202 (T2): recovery transient error preserves stored baseVolumeMul and retries automatically', async () => {
  let recoveryCalls = 0;
  const h = createFadeHarness({
    initialStorage: {
      [STORAGE_KEY]: JSON.stringify({ sourceName: 'BGM', baseVolumeMul: 0.65, updatedAt: 99999 }),
    },
    onObsCall(req) {
      if (req === 'SetInputVolume') {
        recoveryCalls += 1;
        if (recoveryCalls === 1) {
          throw Object.assign(new Error('OBS is not ready'), { code: 207 });
        }
      }
      return {};
    },
  });
  await flushMicrotasks();
  h.connect();
  await flushMicrotasks();

  assert.equal(recoveryCalls, 1);
  assert.ok(h.storageMap.has(STORAGE_KEY), 'stored base volume must remain after transient error');
  assert.equal(JSON.parse(h.storageMap.get(STORAGE_KEY)).baseVolumeMul, 0.65);
  assert.equal(h.getActiveTimerCount(), 1, 'recovery retry timer must be scheduled');

  // 再試行タイマー発火で自動復帰
  await h.stepTimer(1);
  assert.equal(recoveryCalls, 2);
  const setCalls = h.obsCalls.filter((c) => c.req === 'SetInputVolume');
  assert.equal(setCalls[1].args.inputName, 'BGM');
  assert.equal(setCalls[1].args.inputVolumeMul, 0.65);
  assert.equal(h.storageMap.has(STORAGE_KEY), false, 'storage must be cleared after retry succeeds');
  assert.equal(h.elements.get('bgm-info').textContent, '通常音量 (復帰完了)');
});

test('Issue #202 (T2): fadeBgmOut racing with in-flight recovery does not overwrite stored baseVolumeMul with 0', async () => {
  let resolveRecovery = null;
  let firstSetCall = true;
  const h = createFadeHarness({
    initialStorage: {
      [STORAGE_KEY]: JSON.stringify({ sourceName: 'BGM', baseVolumeMul: 0.72, updatedAt: 99999 }),
    },
    onObsCall(req) {
      if (req === 'GetInputVolume') {
        return { inputVolumeMul: 0, inputVolumeDb: -100 };
      }
      if (req === 'SetInputVolume' && firstSetCall) {
        firstSetCall = false;
        return new Promise((resolve) => { resolveRecovery = resolve; });
      }
      return {};
    },
  });
  await flushMicrotasks();
  h.connect();
  await flushMicrotasks();

  assert.equal(typeof resolveRecovery, 'function', 'initial recovery SetInputVolume must be in-flight');

  // 復帰完了前に演奏開始（fadeBgmOut 競合）
  h.playNotes(5);
  await flushMicrotasks();
  await h.drainTimers();

  assert.equal(h.obsCalls.filter((c) => c.req === 'GetInputVolume').length, 0, 'must not call GetInputVolume when baseVolumeMul is already restored');
  assert.equal(JSON.parse(h.storageMap.get(STORAGE_KEY)).baseVolumeMul, 0.72, 'stored baseVolumeMul must not be overwritten with 0');

  // 遅れて完了した旧復帰リクエストは無視されること
  resolveRecovery({});
  await flushMicrotasks();
  assert.equal(JSON.parse(h.storageMap.get(STORAGE_KEY)).baseVolumeMul, 0.72, 'stale recovery completion must not clear storage');

  // 無音5秒で元の 0.72 へ復帰
  h.advanceTime(5000);
  h.emitVolumeMeter(0);
  await flushMicrotasks();
  await h.drainTimers();

  const setCalls = h.obsCalls.filter((c) => c.req === 'SetInputVolume');
  assert.equal(setCalls[setCalls.length - 1].args.inputVolumeMul, 0.72);
  assert.equal(h.storageMap.has(STORAGE_KEY), false);
});

test('Issue #202 (T6): fadeBgmIn transient error restores isBgmDucked, throttles retries, and auto-recovers on next silence tick', async () => {
  let shouldFailFadeIn = false;
  const h = createFadeHarness({
    onObsCall(req, args) {
      if (req === 'GetInputVolume') {
        return { inputVolumeMul: 0.8, inputVolumeDb: -1.94 };
      }
      if (req === 'SetInputVolume' && shouldFailFadeIn) {
        shouldFailFadeIn = false;
        throw Object.assign(new Error('OBS is not ready'), { code: 207 });
      }
      return {};
    },
  });
  await flushMicrotasks();
  h.connect();
  await flushMicrotasks();

  // 通常ダッキング完了
  h.playNotes(5);
  await flushMicrotasks();
  await h.drainTimers();

  const callsAfterDuck = h.obsCalls.filter((c) => c.req === 'SetInputVolume').length;
  shouldFailFadeIn = true;

  // 無音5秒でフェードイン試行 -> 一時エラー発生
  h.advanceTime(5000);
  h.emitVolumeMeter(0);
  await flushMicrotasks();

  const callsAfterFail = h.obsCalls.filter((c) => c.req === 'SetInputVolume').length;
  assert.equal(callsAfterFail, callsAfterDuck + 1);
  assert.ok(h.storageMap.has(STORAGE_KEY), 'storage must stay intact after transient fade-in error');
  assert.ok(h.elements.get('bgm-info').textContent.includes('一時エラー'));

  // クールダウン中は連打されない
  h.advanceTime(500);
  h.emitVolumeMeter(0);
  await flushMicrotasks();
  assert.equal(h.obsCalls.filter((c) => c.req === 'SetInputVolume').length, callsAfterFail, 'must throttle immediate retries');

  // クールダウン経過後の無音継続で自動再試行 -> 0.8 へ復帰完了
  h.advanceTime(1600);
  h.emitVolumeMeter(0);
  await flushMicrotasks();
  await h.drainTimers();

  const finalSetCalls = h.obsCalls.filter((c) => c.req === 'SetInputVolume');
  assert.equal(finalSetCalls[finalSetCalls.length - 1].args.inputVolumeMul, 0.8);
  assert.equal(h.storageMap.has(STORAGE_KEY), false);
  assert.equal(h.elements.get('bgm-info').textContent, '通常音量 (無音5秒検知)');
});

test('Issue #218: Web Worker timer drives fade while tab is hidden and beforeunload terminates worker', async () => {
  const h = createFadeHarness({
    workerMode: 'mock',
    visibilityState: 'hidden',
  });
  await flushMicrotasks();
  h.connect();
  await flushMicrotasks();

  h.playNotes(5);
  await flushMicrotasks();
  assert.equal(h.getWorkerTimerCount(), 1, 'fade step must be scheduled on Web Worker');
  assert.equal(h.getTimeoutTimerCount(), 0, 'main-thread setTimeout must not be used when Worker is active');

  await h.drainTimers();
  const fadeOutCalls = h.obsCalls.filter((c) => c.req === 'SetInputVolume');
  assert.equal(fadeOutCalls.length, 24);
  assert.equal(fadeOutCalls[fadeOutCalls.length - 1].args.inputVolumeMul, 0);

  const diag = h.getDiag();
  assert.ok(diag.length > 0);
  const startEv = diag.find((d) => d.event === 'start' && d.direction === 'out');
  const completeEv = diag.find((d) => d.event === 'complete' && d.direction === 'out');
  assert.equal(startEv.timerBackend, 'worker');
  assert.equal(startEv.visibilityState, 'hidden');
  assert.equal(completeEv.timerBackend, 'worker');
  assert.equal(completeEv.volumeMul, 0);

  h.triggerBeforeUnload();
  assert.equal(h.getWorkerTerminatedCount(), 1, 'beforeunload must terminate Web Worker');
});

test('Issue #218: elapsed-time progress converges cleanly under severe timer throttling and logs delay warning', async () => {
  const h = createFadeHarness({
    workerMode: 'mock',
    visibilityState: 'hidden',
  });
  await flushMicrotasks();
  h.connect();
  await flushMicrotasks();

  h.playNotes(5);
  await flushMicrotasks();

  // タイマーが大幅に間引かれた状況をシミュレート (600ms + 700ms の2回で 1200ms 超過)
  await h.stepTimer(1, 600);
  await h.stepTimer(1, 700);

  const setCalls = h.obsCalls.filter((c) => c.req === 'SetInputVolume');
  assert.equal(setCalls.length, 3, 'throttled fade must converge in 3 steps instead of stalling');
  assert.equal(setCalls[setCalls.length - 1].args.inputVolumeMul, 0);
  assert.equal(h.getActiveTimerCount(), 0);
  assert.ok(
    h.consoleWarns.some((w) => w.includes('stepGapMs=600')),
    'abnormal stepGapMs (>250ms) must emit console.warn'
  );
});

test('Issue #218 (T4): Worker constructor failure and runtime onerror fall back to setTimeout with warning', async () => {
  // Case 1: Worker constructor throws
  const hThrow = createFadeHarness({ workerMode: 'throw' });
  await flushMicrotasks();
  hThrow.connect();
  await flushMicrotasks();

  hThrow.playNotes(5);
  await flushMicrotasks();
  assert.equal(hThrow.getTimeoutTimerCount(), 1, 'must fall back to setTimeout');
  await hThrow.drainTimers();
  assert.equal(hThrow.obsCalls.filter((c) => c.req === 'SetInputVolume').pop().args.inputVolumeMul, 0);
  assert.ok(hThrow.consoleWarns.some((w) => w.includes('setTimeout')));
  assert.equal(hThrow.getDiag().find((d) => d.event === 'complete').timerBackend, 'timeout');

  // Case 2: Runtime worker.onerror mid-fade
  const hErr = createFadeHarness({ workerMode: 'mock' });
  await flushMicrotasks();
  hErr.connect();
  await flushMicrotasks();

  hErr.playNotes(5);
  await flushMicrotasks();
  await hErr.stepTimer(3);
  assert.equal(hErr.getWorkerTimerCount(), 1);

  hErr.triggerWorkerError('script load error');
  assert.equal(hErr.getWorkerTerminatedCount(), 1);
  assert.equal(hErr.getTimeoutTimerCount(), 1, 'pending worker sleep must transition to setTimeout');
  await hErr.drainTimers();
  assert.equal(hErr.obsCalls.filter((c) => c.req === 'SetInputVolume').pop().args.inputVolumeMul, 0);
  assert.equal(hErr.getDiag().find((d) => d.event === 'complete').timerBackend, 'timeout');
});

test('Issue #218: separate fadeOutMs / fadeInMs, 0ms immediate switch, and short (<50ms) duration', async () => {
  // 1. Separate durations: out=400ms (8 steps), in=2500ms (50 steps)
  const hSep = createFadeHarness({
    workerMode: 'mock',
    initialEnv: {
      OBS_DEFAULT_ADDRESS: 'ws://localhost:4455',
      OBS_DEFAULT_PASSWORD: '',
      OBS_MEDIA_SOURCES: { keyboardBgm: 'BGM' },
      OBS_AUDIO_SOURCES: { desktop: 'Desktop Audio' },
      KEYBOARD_BGM_FADE_OUT_MS: 400,
      KEYBOARD_BGM_FADE_IN_MS: 2500,
    },
  });
  await flushMicrotasks();
  hSep.connect();
  await flushMicrotasks();

  hSep.playNotes(5);
  await flushMicrotasks();
  await hSep.drainTimers();
  const outCalls = hSep.obsCalls.filter((c) => c.req === 'SetInputVolume');
  assert.equal(outCalls.length, 8, '400ms / 50ms = 8 steps');
  assert.equal(outCalls[outCalls.length - 1].args.inputVolumeMul, 0);

  hSep.advanceTime(5000);
  hSep.emitVolumeMeter(0);
  await flushMicrotasks();
  await hSep.drainTimers();
  const allCalls = hSep.obsCalls.filter((c) => c.req === 'SetInputVolume');
  assert.equal(allCalls.length - outCalls.length, 50, '2500ms / 50ms = 50 steps');
  assert.equal(allCalls[allCalls.length - 1].args.inputVolumeMul, 0.8);

  // 2. 0ms immediate switch (no timer sleep at all)
  const hZero = createFadeHarness({
    workerMode: 'mock',
    initialEnv: {
      OBS_DEFAULT_ADDRESS: 'ws://localhost:4455',
      OBS_DEFAULT_PASSWORD: '',
      OBS_MEDIA_SOURCES: { keyboardBgm: 'BGM' },
      OBS_AUDIO_SOURCES: { desktop: 'Desktop Audio' },
      KEYBOARD_BGM_FADE_OUT_MS: 0,
      KEYBOARD_BGM_FADE_IN_MS: 0,
    },
  });
  await flushMicrotasks();
  hZero.connect();
  await flushMicrotasks();

  hZero.playNotes(5);
  await flushMicrotasks();
  assert.equal(hZero.getActiveTimerCount(), 0, '0ms fade must not schedule any timer');
  assert.equal(hZero.obsCalls.filter((c) => c.req === 'SetInputVolume').length, 1);
  assert.equal(hZero.obsCalls.filter((c) => c.req === 'SetInputVolume')[0].args.inputVolumeMul, 0);
  assert.equal(hZero.getDiag().find((d) => d.event === 'complete' && d.direction === 'out').timerBackend, 'immediate');

  hZero.advanceTime(5000);
  hZero.emitVolumeMeter(0);
  await flushMicrotasks();
  assert.equal(hZero.getActiveTimerCount(), 0);
  const zeroSetCalls = hZero.obsCalls.filter((c) => c.req === 'SetInputVolume');
  assert.equal(zeroSetCalls.length, 2);
  assert.equal(zeroSetCalls[1].args.inputVolumeMul, 0.8);

  // 3. Short duration (1..49ms): 30ms completes in 1 step with exact target
  const hShort = createFadeHarness({
    workerMode: 'mock',
    initialEnv: {
      OBS_DEFAULT_ADDRESS: 'ws://localhost:4455',
      OBS_DEFAULT_PASSWORD: '',
      OBS_MEDIA_SOURCES: { keyboardBgm: 'BGM' },
      OBS_AUDIO_SOURCES: { desktop: 'Desktop Audio' },
      KEYBOARD_BGM_FADE_OUT_MS: 30,
      KEYBOARD_BGM_FADE_IN_MS: 25,
    },
  });
  await flushMicrotasks();
  hShort.connect();
  await flushMicrotasks();
  hShort.playNotes(5);
  await flushMicrotasks();
  await hShort.drainTimers();
  const shortOut = hShort.obsCalls.filter((c) => c.req === 'SetInputVolume');
  assert.equal(shortOut.length, 1);
  assert.equal(shortOut[0].args.inputVolumeMul, 0);
});

test('Issue #218: diagnostic ring buffer is capped at 100 entries and ?bgm_debug=1 / query overrides work', async () => {
  const h = createFadeHarness({
    workerMode: 'mock',
    locationSearch: '?fade_out_ms=200&fade_in_ms=200&bgm_debug=1',
  });
  await flushMicrotasks();
  h.connect();
  await flushMicrotasks();

  // Trigger multiple fades to exceed 100 diag entries
  for (let cycle = 0; cycle < 15; cycle++) {
    h.playNotes(5);
    await flushMicrotasks();
    await h.drainTimers();
    h.advanceTime(5000);
    h.emitVolumeMeter(0);
    await flushMicrotasks();
    await h.drainTimers();
  }

  const diag = h.getDiag();
  assert.equal(diag.length, 100, 'ring buffer must cap at 100 entries');
  assert.ok(h.consoleInfos.some((line) => line.includes('BGM fade out step')), '?bgm_debug=1 must log step events');
  assert.equal(diag[diag.length - 1].durationMs, 200, 'query override fade_in_ms=200 must apply');
});

test('Issue #218: fade-timer-worker.js posts tick for active token and respects cancel/supersede', () => {
  const posted = [];
  const timers = new Map();
  let nextId = 1;
  const workerSandbox = {
    self: null,
    setTimeout(fn, ms) {
      const id = nextId++;
      timers.set(id, { fn, ms });
      return id;
    },
    clearTimeout(id) {
      timers.delete(id);
    },
    postMessage(msg) {
      posted.push({ type: msg.type, token: msg.token });
    },
  };
  workerSandbox.self = workerSandbox;
  vm.runInNewContext(WORKER_CODE, workerSandbox, { filename: 'KeyboardVisualizer/js/fade-timer-worker.js' });

  // Sleep & tick
  workerSandbox.onmessage({ data: { type: 'sleep', token: 1, ms: 50 } });
  assert.equal(timers.size, 1);
  const firstEntry = Array.from(timers.entries())[0];
  assert.equal(firstEntry[1].ms, 50);
  timers.delete(firstEntry[0]);
  firstEntry[1].fn();
  assert.deepEqual(posted, [{ type: 'tick', token: 1 }]);

  // Sleep & cancel -> timer cleared, no tick
  workerSandbox.onmessage({ data: { type: 'sleep', token: 2, ms: 50 } });
  assert.equal(timers.size, 1);
  workerSandbox.onmessage({ data: { type: 'cancel' } });
  assert.equal(timers.size, 0);
  assert.equal(posted.length, 1);

  // Supersede token 3 with token 4
  workerSandbox.onmessage({ data: { type: 'sleep', token: 3, ms: 50 } });
  workerSandbox.onmessage({ data: { type: 'sleep', token: 4, ms: 20 } });
  assert.equal(timers.size, 1);
  const latestEntry = Array.from(timers.entries())[0];
  assert.equal(latestEntry[1].ms, 20);
  timers.delete(latestEntry[0]);
  latestEntry[1].fn();
  assert.deepEqual(posted[1], { type: 'tick', token: 4 });
});

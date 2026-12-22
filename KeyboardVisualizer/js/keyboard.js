/* ========================================================
 * OBS ＆ 音量監視設定（接続先IPはアクセス元ホストから自動解決）
 * ======================================================== */
const wsHost = (location.hostname && location.hostname !== '') ? location.hostname : 'localhost';
const OBS_CONFIG = {
  // HTTPS ページでは env-config が返すトンネル経由のアドレスを使う (Issue #115)
  address: `ws://${wsHost}:4455`,
  password: '',
  bgmSource: 'BGM',
  monitorAudioSource: 'Desktop Audio',
  fadeOutMs: 1200,
  fadeInMs: 1200,
  silenceDbThreshold: -45, // 無音判定しきい値 (dB)
  silenceDuration: 5000    // 無音継続時間 (ms)
};

// WebSocket 音量段階制御のパラメータ (Issue #202, #218)
const DEFAULT_BGM_FADE_DURATION_MS = 1200;
const MIN_BGM_FADE_DURATION_MS = 0;
const MAX_BGM_FADE_DURATION_MS = 10000;
const BGM_FADE_STEP_MS = 50;
const BGM_FADE_DIAG_LIMIT = 100;
const BGM_FADE_WARN_STEP_GAP_MS = 250;
const BGM_DUCK_STORAGE_KEY = 'obs_widgets_kv_bgm_duck_v1';

function normalizeFadeDurationMs(raw, label) {
  if (raw === undefined || raw === null) return DEFAULT_BGM_FADE_DURATION_MS;
  if (
    typeof raw === 'number' &&
    Number.isInteger(raw) &&
    raw >= MIN_BGM_FADE_DURATION_MS &&
    raw <= MAX_BGM_FADE_DURATION_MS
  ) {
    return raw;
  }
  console.warn(`[KeyboardVisualizer] Invalid ${label} (${raw}); falling back to ${DEFAULT_BGM_FADE_DURATION_MS}ms`);
  return DEFAULT_BGM_FADE_DURATION_MS;
}

function parseQueryParamsMap() {
  const map = Object.create(null);
  const search = (typeof location !== 'undefined' && typeof location.search === 'string') ? location.search : '';
  if (!search || search.length <= 1) return map;
  const raw = search.charAt(0) === '?' ? search.slice(1) : search;
  const parts = raw.split('&');
  for (let i = 0; i < parts.length; i++) {
    const pair = parts[i];
    if (!pair) continue;
    const eqIdx = pair.indexOf('=');
    const rawKey = eqIdx >= 0 ? pair.slice(0, eqIdx) : pair;
    const rawVal = eqIdx >= 0 ? pair.slice(eqIdx + 1) : '';
    try {
      const k = decodeURIComponent(rawKey.replace(/\+/g, ' '));
      const v = decodeURIComponent(rawVal.replace(/\+/g, ' '));
      map[k] = v;
    } catch (_) {}
  }
  return map;
}

function parseFadeQueryOverride(raw, paramName) {
  if (raw === undefined) return null;
  const trimmed = String(raw).trim();
  if (/^[0-9]+$/.test(trimmed)) {
    const n = Number(trimmed);
    if (Number.isInteger(n) && n >= MIN_BGM_FADE_DURATION_MS && n <= MAX_BGM_FADE_DURATION_MS) {
      return n;
    }
  }
  console.warn(`[KeyboardVisualizer] Invalid query parameter ${paramName} (${raw}); ignoring override`);
  return null;
}

function isBgmDebugEnabled() {
  const q = parseQueryParamsMap();
  return q.bgm_debug === '1';
}

function syncObsConfigFromEnv() {
  const env = window.OBSWidgetsEnv || {};
  const media = env.OBS_MEDIA_SOURCES || {};
  const audio = env.OBS_AUDIO_SOURCES || {};
  const query = parseQueryParamsMap();
  OBS_CONFIG.address = env.OBS_DEFAULT_ADDRESS || `ws://${wsHost}:4455`;
  OBS_CONFIG.password = env.OBS_DEFAULT_PASSWORD || '';
  // KeyboardVisualizer 専用の BGM ソースキー (obs_media_sources.keyboardBgm)。
  // 空欄時は既定 'BGM' を使い、旧 obs_media_sources.bgm へはフォールバックしない (Issue #202)。
  OBS_CONFIG.bgmSource = (typeof media.keyboardBgm === 'string' && media.keyboardBgm.trim())
    ? media.keyboardBgm.trim()
    : 'BGM';
  OBS_CONFIG.monitorAudioSource = (typeof audio.desktop === 'string' && audio.desktop.trim())
    ? audio.desktop.trim()
    : 'Desktop Audio';

  const envFadeOut = normalizeFadeDurationMs(env.KEYBOARD_BGM_FADE_OUT_MS, 'KEYBOARD_BGM_FADE_OUT_MS');
  const envFadeIn = normalizeFadeDurationMs(env.KEYBOARD_BGM_FADE_IN_MS, 'KEYBOARD_BGM_FADE_IN_MS');
  const queryFadeOut = parseFadeQueryOverride(query.fade_out_ms, 'fade_out_ms');
  const queryFadeIn = parseFadeQueryOverride(query.fade_in_ms, 'fade_in_ms');
  OBS_CONFIG.fadeOutMs = queryFadeOut !== null ? queryFadeOut : envFadeOut;
  OBS_CONFIG.fadeInMs = queryFadeIn !== null ? queryFadeIn : envFadeIn;
  return OBS_CONFIG;
}
syncObsConfigFromEnv();

(() => {
  'use strict';

  const keyboardWrapper = document.getElementById('keyboard-wrapper');
  const statusBox = document.getElementById('midi-status');
  const runStatus = document.getElementById('run-status');
  const midiInfo = document.getElementById('midi-info');
  const obsInfo = document.getElementById('obs-info');
  const bgmInfo = document.getElementById('bgm-info');
  const meterInfo = document.getElementById('meter-info');
  const noteMonitor = document.getElementById('note-monitor');

  const whiteKeysContainer = document.getElementById('white-keys');
  const blackKeysContainer = document.getElementById('black-keys');

  /* ========================================================
   * ★ 動作状態フラグ（Sキー / コントローラー遠隔操作でトグル） ★
   * ======================================================== */
  let isSuspended = false;

  let midiBroadcastChannel = null;
  try {
    midiBroadcastChannel = new BroadcastChannel('keyboard_visualizer_channel_v1');
  } catch (e) {}

  function broadcastKeyboardState() {
    const hudVisible = !statusBox.classList.contains('hidden');
    const statePayload = {
      type: 'KEYBOARD_STATE',
      suspended: Boolean(isSuspended),
      hudVisible
    };
    if (isObsConnected && obs) {
      obs.call('BroadcastCustomEvent', { eventData: statePayload }).catch(() => {});
    }
    if (midiBroadcastChannel) {
      try {
        midiBroadcastChannel.postMessage(statePayload);
      } catch (e) {}
    }
  }

  function setSuspendState(nextSuspended) {
    isSuspended = Boolean(nextSuspended);

    if (isSuspended) {
      // --- 停止時の処理 ---
      keyboardWrapper.classList.add('suspended');
      runStatus.textContent = '停止中 (PAUSED)';
      runStatus.className = 'status-pause';
      noteMonitor.textContent = '※Sキーまたはコントローラーで再開します';

      // 点灯中の鍵盤をすべて消灯
      allNotesOff();

      // フェード中・ダッキング中だった場合は安全のためにBGMを通常音量に戻す
      if (isBgmDucked || fadeDirection === 'out' || baseVolumeMul !== null) {
        fadeBgmIn('停止中 (待機)', { keepSuspendedUi: true });
      }

      bgmInfo.textContent = '停止中 (待機)';
      bgmInfo.style.color = '#94a3b8';
      meterInfo.textContent = '監視停止中';
      meterInfo.style.color = '#94a3b8';

      // タイマー・打鍵履歴の完全クリア
      noteTimestamps = [];
      emitMidiViewEvent({ action: 'suspend', suspended: true });
    } else {
      // --- 再開時の処理 ---
      keyboardWrapper.classList.remove('suspended');
      runStatus.textContent = '稼働中 (ACTIVE)';
      runStatus.className = 'status-ok';
      noteMonitor.textContent = '鍵盤を弾いてください';
      bgmInfo.textContent = '通常音量';
      bgmInfo.style.color = '#38bdf8';
      lastSoundTime = Date.now();
      noteTimestamps = [];
      emitMidiViewEvent({ action: 'suspend', suspended: false });
    }

    broadcastKeyboardState();
    syncMeterSubscription();
  }

  function toggleSuspend() {
    setSuspendState(!isSuspended);
  }

  function setHudVisibleState(visible) {
    if (visible) {
      statusBox.classList.remove('hidden');
    } else {
      statusBox.classList.add('hidden');
    }
    broadcastKeyboardState();
  }

  function toggleHudVisible() {
    setHudVisibleState(statusBox.classList.contains('hidden'));
  }

  function handleRemoteKeyboardControl(data) {
    if (!data || data.type !== 'KEYBOARD_CONTROL') return;
    if (data.action === 'toggleSuspend') {
      toggleSuspend();
    } else if (data.action === 'setSuspend' && typeof data.suspended === 'boolean') {
      setSuspendState(data.suspended);
    } else if (data.action === 'toggleHud') {
      toggleHudVisible();
    } else if (data.action === 'setHud' && typeof data.hudVisible === 'boolean') {
      setHudVisibleState(data.hudVisible);
    } else if (data.action === 'requestState') {
      broadcastKeyboardState();
    }
  }

  if (midiBroadcastChannel) {
    midiBroadcastChannel.onmessage = (ev) => {
      handleRemoteKeyboardControl(ev.data);
    };
  }

  // キーボード操作リスナー
  window.addEventListener('keydown', (e) => {
    // Hキー: ステータス表示切替
    if (e.key === 'h' || e.key === 'H') {
      toggleHudVisible();
    }
    // Sキー: プログラム全体の停止/再開
    if (e.key === 's' || e.key === 'S') {
      toggleSuspend();
    }
  });

  /* ========================================================
   * OBS WebSocket 接続 & 音量監視 (shared/obs-client.js 共通ラッパー使用)
   * ======================================================== */
  let obs = null;
  let isObsConnected = false;

  let isBgmDucked = false;
  let fadeDirection = null; // 'out' | 'in' | null
  let fadeEpoch = 0;
  let baseVolumeMul = null;
  let currentVolumeMul = null;
  let activeFadeTimerId = null;
  let activeFadeTimerResolve = null;
  let activeFadeTimerToken = null;
  let activeFadeTimerBackend = null; // 'worker' | 'timeout' | null
  let activeFadeTimerMs = 0;
  let fadeTimerWorker = null;
  let fadeWorkerFailed = false;
  let fadeTimerTokenSeq = 0;
  let recoveryRetryTimerId = null;
  let bgmFadeInRetryAfter = 0;
  const BGM_RECOVERY_RETRY_MS = 2000;
  const BGM_FADE_IN_RETRY_COOLDOWN_MS = 2000;
  let noteTimestamps = [];
  let lastSoundTime = Date.now();

  // フェード診断リングバッファ (Issue #218 / T10, 上限 100 件)
  const bgmFadeDiag = [];
  window.__kvBgmFadeDiag = bgmFadeDiag;

  function getVisibilityState() {
    if (typeof document !== 'undefined' && typeof document.visibilityState === 'string') {
      return document.visibilityState;
    }
    return 'unknown';
  }

  function logFadeInfo(...args) {
    if (typeof console.info === 'function') {
      console.info(...args);
    } else if (typeof console.log === 'function') {
      console.log(...args);
    }
  }

  function recordFadeDiag(entry) {
    const rec = {
      ts: Date.now(),
      epoch: entry.epoch,
      direction: entry.direction,
      event: entry.event,
      timerBackend: entry.timerBackend,
      visibilityState: getVisibilityState(),
      elapsedMs: entry.elapsedMs,
      stepGapMs: entry.stepGapMs,
      durationMs: entry.durationMs,
      volumeMul: entry.volumeMul,
    };
    bgmFadeDiag.push(rec);
    if (bgmFadeDiag.length > BGM_FADE_DIAG_LIMIT) {
      bgmFadeDiag.shift();
    }

    if (rec.event === 'start' || rec.event === 'complete') {
      logFadeInfo(
        `[KeyboardVisualizer] BGM fade ${rec.direction} ${rec.event}` +
        ` (epoch=${rec.epoch}, backend=${rec.timerBackend}, visibility=${rec.visibilityState},` +
        ` elapsedMs=${rec.elapsedMs}, durationMs=${rec.durationMs}, volumeMul=${rec.volumeMul})`
      );
    } else if (rec.event === 'step') {
      if (typeof rec.stepGapMs === 'number' && rec.stepGapMs > BGM_FADE_WARN_STEP_GAP_MS) {
        console.warn(
          `[KeyboardVisualizer] BGM fade step delay detected: stepGapMs=${rec.stepGapMs}` +
          ` (epoch=${rec.epoch}, direction=${rec.direction}, backend=${rec.timerBackend},` +
          ` visibility=${rec.visibilityState}, elapsedMs=${rec.elapsedMs}/${rec.durationMs})`
        );
      } else if (isBgmDebugEnabled()) {
        logFadeInfo(
          `[KeyboardVisualizer] BGM fade ${rec.direction} step` +
          ` (epoch=${rec.epoch}, backend=${rec.timerBackend}, visibility=${rec.visibilityState},` +
          ` elapsedMs=${rec.elapsedMs}, stepGapMs=${rec.stepGapMs}, volumeMul=${rec.volumeMul})`
        );
      }
    } else if (rec.event === 'cancel' && isBgmDebugEnabled()) {
      logFadeInfo(
        `[KeyboardVisualizer] BGM fade ${rec.direction} cancel` +
        ` (epoch=${rec.epoch}, backend=${rec.timerBackend}, visibility=${rec.visibilityState},` +
        ` elapsedMs=${rec.elapsedMs}, durationMs=${rec.durationMs})`
      );
    }
  }

  function terminateFadeTimerWorker() {
    if (fadeTimerWorker) {
      try {
        fadeTimerWorker.terminate();
      } catch (_) {}
      fadeTimerWorker = null;
    }
  }

  function scheduleTimeoutFallbackForPending(ms) {
    if (!activeFadeTimerResolve) return;
    activeFadeTimerBackend = 'timeout';
    activeFadeTimerToken = null;
    const waitMs = (typeof ms === 'number' && Number.isFinite(ms) && ms >= 0) ? ms : BGM_FADE_STEP_MS;
    activeFadeTimerId = setTimeout(() => {
      activeFadeTimerId = null;
      activeFadeTimerBackend = null;
      activeFadeTimerMs = 0;
      const resolve = activeFadeTimerResolve;
      activeFadeTimerResolve = null;
      if (resolve) resolve();
    }, waitMs);
  }

  function ensureFadeTimerWorker() {
    if (fadeWorkerFailed) return null;
    if (fadeTimerWorker) return fadeTimerWorker;
    if (typeof Worker !== 'function') {
      fadeWorkerFailed = true;
      console.warn('[KeyboardVisualizer] Web Worker 非対応のため setTimeout フォールバックを使用します');
      return null;
    }
    try {
      const worker = new Worker('js/fade-timer-worker.js');
      worker.onmessage = (ev) => {
        const msg = ev && ev.data;
        if (!msg || msg.type !== 'tick') return;
        if (activeFadeTimerToken === null || msg.token !== activeFadeTimerToken) return;
        activeFadeTimerToken = null;
        activeFadeTimerBackend = null;
        activeFadeTimerMs = 0;
        const resolve = activeFadeTimerResolve;
        activeFadeTimerResolve = null;
        if (resolve) resolve();
      };
      worker.onerror = (err) => {
        const detail = (err && err.message) ? err.message : String(err || 'worker error');
        console.warn(`[KeyboardVisualizer] BGM フェード用 Web Worker エラーのため setTimeout へフォールバックします: ${detail}`);
        terminateFadeTimerWorker();
        fadeWorkerFailed = true;
        if (activeFadeTimerResolve && activeFadeTimerBackend === 'worker') {
          scheduleTimeoutFallbackForPending(activeFadeTimerMs);
        }
      };
      fadeTimerWorker = worker;
      return fadeTimerWorker;
    } catch (err) {
      const detail = (err && err.message) ? err.message : String(err || 'worker init failed');
      console.warn(`[KeyboardVisualizer] BGM フェード用 Web Worker 生成失敗のため setTimeout へフォールバックします: ${detail}`);
      fadeWorkerFailed = true;
      return null;
    }
  }

  function cancelRecoveryRetryTimer() {
    if (recoveryRetryTimerId !== null) {
      clearTimeout(recoveryRetryTimerId);
      recoveryRetryTimerId = null;
    }
  }

  function scheduleRecoveryRetry() {
    cancelRecoveryRetryTimer();
    if (!isObsConnected || !obs) return;
    recoveryRetryTimerId = setTimeout(() => {
      recoveryRetryTimerId = null;
      if (!isObsConnected || !obs || fadeDirection !== null) return;
      recoverDuckedBgmOnConnect();
    }, BGM_RECOVERY_RETRY_MS);
  }

  function cancelActiveFadeTimer() {
    if (activeFadeTimerId !== null) {
      clearTimeout(activeFadeTimerId);
      activeFadeTimerId = null;
    }
    if (activeFadeTimerBackend === 'worker' && fadeTimerWorker) {
      try {
        fadeTimerWorker.postMessage({ type: 'cancel' });
      } catch (_) {}
    }
    activeFadeTimerToken = null;
    activeFadeTimerBackend = null;
    activeFadeTimerMs = 0;
    if (activeFadeTimerResolve) {
      const resolve = activeFadeTimerResolve;
      activeFadeTimerResolve = null;
      resolve();
    }
  }

  function sleepFadeStep(ms) {
    cancelActiveFadeTimer();
    const waitMs = (typeof ms === 'number' && Number.isFinite(ms) && ms >= 0) ? ms : 0;
    const worker = ensureFadeTimerWorker();
    return new Promise((resolve) => {
      activeFadeTimerResolve = resolve;
      activeFadeTimerMs = waitMs;
      if (worker) {
        const token = ++fadeTimerTokenSeq;
        activeFadeTimerToken = token;
        activeFadeTimerBackend = 'worker';
        try {
          worker.postMessage({ type: 'sleep', token, ms: waitMs });
          return;
        } catch (err) {
          const detail = (err && err.message) ? err.message : String(err || 'postMessage failed');
          console.warn(`[KeyboardVisualizer] BGM フェード用 Web Worker 送信失敗のため setTimeout へフォールバックします: ${detail}`);
          terminateFadeTimerWorker();
          fadeWorkerFailed = true;
        }
      }
      scheduleTimeoutFallbackForPending(waitMs);
    });
  }

  window.addEventListener('beforeunload', () => {
    fadeEpoch += 1;
    cancelActiveFadeTimer();
    cancelRecoveryRetryTimer();
    terminateFadeTimerWorker();
  });

  function savePendingBaseVolume(sourceName, volumeMul) {
    try {
      if (typeof localStorage === 'undefined' || !localStorage) return;
      localStorage.setItem(BGM_DUCK_STORAGE_KEY, JSON.stringify({
        sourceName,
        baseVolumeMul: volumeMul,
        updatedAt: Date.now()
      }));
    } catch (_) {}
  }

  function clearPendingBaseVolume() {
    try {
      if (typeof localStorage === 'undefined' || !localStorage) return;
      localStorage.removeItem(BGM_DUCK_STORAGE_KEY);
    } catch (_) {}
  }

  function loadPendingBaseVolume() {
    try {
      if (typeof localStorage === 'undefined' || !localStorage) return null;
      const raw = localStorage.getItem(BGM_DUCK_STORAGE_KEY);
      if (!raw) return null;
      const parsed = JSON.parse(raw);
      if (
        !parsed ||
        typeof parsed !== 'object' ||
        Array.isArray(parsed) ||
        typeof parsed.sourceName !== 'string' ||
        !parsed.sourceName.trim() ||
        typeof parsed.baseVolumeMul !== 'number' ||
        !Number.isFinite(parsed.baseVolumeMul) ||
        parsed.baseVolumeMul < 0
      ) {
        clearPendingBaseVolume();
        return null;
      }
      return {
        sourceName: parsed.sourceName.trim(),
        baseVolumeMul: parsed.baseVolumeMul
      };
    } catch (_) {
      clearPendingBaseVolume();
      return null;
    }
  }

  function classifyObsError(err) {
    const code = err && typeof err.code === 'number' ? err.code : null;
    const msg = err && err.message ? String(err.message) : '';
    if (code === 600 || /ResourceNotFound|No source was found|not found/i.test(msg)) {
      return 'resource_not_found';
    }
    if (code === 207 || /NotReady|not connected|socket|closed|timeout/i.test(msg)) {
      return 'transient';
    }
    return 'unknown';
  }

  function reportBgmError(actionLabel, sourceName, err) {
    const kind = classifyObsError(err);
    const detail = (err && err.message) ? err.message : String(err || 'unknown error');
    if (kind === 'resource_not_found') {
      console.warn(`[KeyboardVisualizer] BGM ${actionLabel} 失敗 (ソース未検出: ${sourceName}):`, detail);
      if (!isSuspended) {
        bgmInfo.textContent = `エラー: ソース未検出 (${sourceName})`;
        bgmInfo.style.color = '#ef4444';
      }
    } else if (kind === 'transient') {
      console.warn(`[KeyboardVisualizer] BGM ${actionLabel} 一時エラー (${sourceName}):`, detail);
      if (!isSuspended) {
        bgmInfo.textContent = '一時エラー (OBS 未準備/切断)';
        bgmInfo.style.color = '#f59e0b';
      }
    } else {
      console.error(`[KeyboardVisualizer] BGM ${actionLabel} エラー (${sourceName}):`, err);
      if (!isSuspended) {
        bgmInfo.textContent = 'BGM制御エラー';
        bgmInfo.style.color = '#ef4444';
      }
    }
    return kind;
  }

  async function recoverDuckedBgmOnConnect() {
    cancelRecoveryRetryTimer();
    if (!isObsConnected || !obs) return;

    let targetSource = OBS_CONFIG.bgmSource;
    let targetVol = null;
    if (typeof baseVolumeMul === 'number' && Number.isFinite(baseVolumeMul) && baseVolumeMul >= 0) {
      targetVol = baseVolumeMul;
    } else {
      const stored = loadPendingBaseVolume();
      if (stored) {
        targetSource = stored.sourceName;
        targetVol = stored.baseVolumeMul;
        if (stored.sourceName === OBS_CONFIG.bgmSource) {
          baseVolumeMul = stored.baseVolumeMul;
        }
      }
    }
    if (targetVol === null) return;

    fadeEpoch += 1;
    cancelActiveFadeTimer();
    const myEpoch = fadeEpoch;
    fadeDirection = 'in';

    try {
      await obs.call('SetInputVolume', {
        inputName: targetSource,
        inputVolumeMul: targetVol
      });
      if (myEpoch !== fadeEpoch) return;
      isBgmDucked = false;
      fadeDirection = null;
      baseVolumeMul = null;
      currentVolumeMul = null;
      bgmFadeInRetryAfter = 0;
      clearPendingBaseVolume();
      if (!isSuspended) {
        bgmInfo.textContent = '通常音量 (復帰完了)';
        bgmInfo.style.color = '#38bdf8';
      }
    } catch (err) {
      if (myEpoch !== fadeEpoch) return;
      fadeDirection = null;
      const kind = reportBgmError('再接続復帰', targetSource, err);
      if (kind === 'resource_not_found') {
        isBgmDucked = false;
        baseVolumeMul = null;
        currentVolumeMul = null;
        bgmFadeInRetryAfter = 0;
        clearPendingBaseVolume();
      } else {
        scheduleRecoveryRetry();
      }
    }
  }

  // 購読セット (Issue #143 / P-05): 65536 = InputVolumeMeters
  const EVENT_SUBSCRIPTIONS_FULL = (1023 | 65536);
  const EVENT_SUBSCRIPTIONS_NO_METERS = 1023;

  let obsClient = null;

  function initAndConnectObs() {
    // configReady 解決後 (または失敗時フォールバック) に最新値を再同期して接続 (Issue #198)
    syncObsConfigFromEnv();
    obsClient = window.OBSWidgetsClient.createManagedObsClient({
      addresses: (window.OBSWidgetsEnv && window.OBSWidgetsEnv.OBS_FALLBACK_ADDRESSES) || [OBS_CONFIG.address],
      password: OBS_CONFIG.password,
      eventSubscriptions: EVENT_SUBSCRIPTIONS_FULL,
      reconnectDelayMs: 3500,
      setupListeners: (instance) => {
        instance.on('InputVolumeMeters', handleVolumeMeters);
        instance.on('CustomEvent', (raw) => {
          const data = (raw && raw.eventData) || raw;
          handleRemoteKeyboardControl(data);
        });
      },
      onConnected: (instance) => {
        obs = instance;
        isObsConnected = true;
        obsInfo.textContent = '接続完了 (音量監視中)';
        obsInfo.className = 'status-ok';
        broadcastKeyboardState();
        syncMeterSubscription();
        recoverDuckedBgmOnConnect();
      },
      onDisconnected: (err) => {
        isObsConnected = false;
        // 進行中フェードとタイマーを必ず破棄 (T5 / ST-3)
        fadeEpoch += 1;
        cancelActiveFadeTimer();
        cancelRecoveryRetryTimer();
        fadeDirection = null;
        obsInfo.textContent = err && err.message ? `切断/再接続中 (${err.message})` : '切断 (再接続中...)';
        obsInfo.className = 'status-err';
      }
    });
    obsClient.connect();
  }

  // 停止/稼働状態に合わせて InputVolumeMeters の購読を付け替える (Issue #143 / P-05)。
  // 停止中はメーターを使う処理が存在せず、OBS 側の毎秒約20回の送信も止まる。
  // 再接続時は接続オプションの購読 (FULL) で Identify されるため、onConnected からも呼んで状態に揃える。
  async function syncMeterSubscription() {
    if (!isObsConnected || !obs) return;
    const eventSubscriptions = isSuspended ? EVENT_SUBSCRIPTIONS_NO_METERS : EVENT_SUBSCRIPTIONS_FULL;
    try {
      await obs.reidentify({ eventSubscriptions });
    } catch (_) {}
  }

  function connectOBS() {
    const env = window.OBSWidgetsEnv;
    if (env && env.configReady && typeof env.configReady.then === 'function') {
      env.configReady
        .then(() => {
          initAndConnectObs();
        })
        .catch(() => {
          initAndConnectObs();
        });
      return;
    }
    initAndConnectObs();
  }

  function easeInOutCosine(t) {
    return 0.5 - 0.5 * Math.cos(Math.PI * t);
  }

  async function fadeBgmOut() {
    if (!isObsConnected || !obs) return;
    if (isBgmDucked || fadeDirection === 'out') return;

    const sourceName = OBS_CONFIG.bgmSource;
    cancelRecoveryRetryTimer();
    fadeEpoch += 1;
    cancelActiveFadeTimer();
    const myEpoch = fadeEpoch;
    fadeDirection = 'out';

    let startVol;
    // 基準音量は通常状態からの初回遷移時のみ GetInputVolume で取得・固定する (T2)
    if (baseVolumeMul === null) {
      const stored = loadPendingBaseVolume();
      if (stored && stored.sourceName === sourceName) {
        // 未復帰レコードがあれば優先採用し、GetInputVolume の 0 で上書きしない (T2)
        baseVolumeMul = stored.baseVolumeMul;
        startVol = (typeof currentVolumeMul === 'number' && Number.isFinite(currentVolumeMul))
          ? currentVolumeMul
          : 0;
      } else {
        let volRes;
        try {
          volRes = await obs.call('GetInputVolume', { inputName: sourceName });
        } catch (err) {
          if (myEpoch !== fadeEpoch) return;
          fadeDirection = null;
          reportBgmError('基準音量取得', sourceName, err);
          return;
        }
        if (myEpoch !== fadeEpoch || !isObsConnected || !obs) return;

        const rawMul = volRes && typeof volRes.inputVolumeMul === 'number' ? volRes.inputVolumeMul : NaN;
        if (!Number.isFinite(rawMul) || rawMul < 0) {
          fadeDirection = null;
          reportBgmError('基準音量取得', sourceName, new Error('invalid inputVolumeMul'));
          return;
        }
        baseVolumeMul = rawMul;
        currentVolumeMul = rawMul;
        startVol = rawMul;
        savePendingBaseVolume(sourceName, baseVolumeMul);
      }
    } else {
      // フェードイン途中からの折り返し: baseVolumeMul は上書きせず現在音量から減衰する (T2)
      startVol = (typeof currentVolumeMul === 'number' && Number.isFinite(currentVolumeMul))
        ? currentVolumeMul
        : baseVolumeMul;
    }

    isBgmDucked = true;
    bgmFadeInRetryAfter = 0;
    bgmInfo.textContent = 'フェードアウト中 (演奏開始)';
    bgmInfo.style.color = '#f43f5e';

    const durationMs = normalizeFadeDurationMs(OBS_CONFIG.fadeOutMs, 'OBS_CONFIG.fadeOutMs');
    const startTime = Date.now();
    let timerBackend = durationMs === 0
      ? 'immediate'
      : (ensureFadeTimerWorker() ? 'worker' : 'timeout');

    recordFadeDiag({
      epoch: myEpoch,
      direction: 'out',
      event: 'start',
      timerBackend,
      elapsedMs: 0,
      stepGapMs: 0,
      durationMs,
      volumeMul: startVol,
    });

    try {
      if (durationMs === 0) {
        if (myEpoch !== fadeEpoch || !isObsConnected || !obs) {
          recordFadeDiag({
            epoch: myEpoch,
            direction: 'out',
            event: 'cancel',
            timerBackend,
            elapsedMs: Math.max(0, Date.now() - startTime),
            stepGapMs: 0,
            durationMs,
            volumeMul: currentVolumeMul,
          });
          return;
        }
        await obs.call('SetInputVolume', {
          inputName: sourceName,
          inputVolumeMul: 0
        });
        if (myEpoch !== fadeEpoch) {
          recordFadeDiag({
            epoch: myEpoch,
            direction: 'out',
            event: 'cancel',
            timerBackend,
            elapsedMs: Math.max(0, Date.now() - startTime),
            stepGapMs: 0,
            durationMs,
            volumeMul: currentVolumeMul,
          });
          return;
        }
        currentVolumeMul = 0;
        recordFadeDiag({
          epoch: myEpoch,
          direction: 'out',
          event: 'step',
          timerBackend,
          elapsedMs: Math.max(0, Date.now() - startTime),
          stepGapMs: 0,
          durationMs,
          volumeMul: 0,
        });
      } else {
        const tickMs = Math.min(BGM_FADE_STEP_MS, durationMs);
        let lastStepTs = startTime;
        let isFirstStep = true;
        while (true) {
          if (myEpoch !== fadeEpoch || !isObsConnected || !obs) {
            recordFadeDiag({
              epoch: myEpoch,
              direction: 'out',
              event: 'cancel',
              timerBackend,
              elapsedMs: Math.max(0, Date.now() - startTime),
              stepGapMs: 0,
              durationMs,
              volumeMul: currentVolumeMul,
            });
            return;
          }
          const now = Date.now();
          const elapsedMs = Math.max(0, now - startTime);
          const stepGapMs = isFirstStep ? 0 : Math.max(0, now - lastStepTs);
          isFirstStep = false;
          lastStepTs = now;

          const effectiveElapsedMs = Math.min(durationMs, elapsedMs + tickMs);
          const progress = Math.min(1, effectiveElapsedMs / durationMs);
          const nextVol = (progress >= 1)
            ? 0
            : Math.max(0, startVol * (1 - easeInOutCosine(progress)));

          await obs.call('SetInputVolume', {
            inputName: sourceName,
            inputVolumeMul: nextVol
          });
          if (myEpoch !== fadeEpoch) {
            recordFadeDiag({
              epoch: myEpoch,
              direction: 'out',
              event: 'cancel',
              timerBackend,
              elapsedMs: Math.max(0, Date.now() - startTime),
              stepGapMs,
              durationMs,
              volumeMul: currentVolumeMul,
            });
            return;
          }
          currentVolumeMul = nextVol;
          timerBackend = (fadeTimerWorker && !fadeWorkerFailed) ? 'worker' : 'timeout';
          recordFadeDiag({
            epoch: myEpoch,
            direction: 'out',
            event: 'step',
            timerBackend,
            elapsedMs,
            stepGapMs,
            durationMs,
            volumeMul: nextVol,
          });
          if (progress >= 1) break;

          const remainingMs = Math.max(0, durationMs - effectiveElapsedMs);
          const sleepMs = Math.min(tickMs, remainingMs);
          await sleepFadeStep(sleepMs);
          if (myEpoch !== fadeEpoch) {
            recordFadeDiag({
              epoch: myEpoch,
              direction: 'out',
              event: 'cancel',
              timerBackend: (fadeTimerWorker && !fadeWorkerFailed) ? 'worker' : 'timeout',
              elapsedMs: Math.max(0, Date.now() - startTime),
              stepGapMs: 0,
              durationMs,
              volumeMul: currentVolumeMul,
            });
            return;
          }
        }
      }
      if (myEpoch !== fadeEpoch) return;
      fadeDirection = null;
      recordFadeDiag({
        epoch: myEpoch,
        direction: 'out',
        event: 'complete',
        timerBackend: durationMs === 0 ? 'immediate' : ((fadeTimerWorker && !fadeWorkerFailed) ? 'worker' : 'timeout'),
        elapsedMs: Math.max(0, Date.now() - startTime),
        stepGapMs: 0,
        durationMs,
        volumeMul: 0,
      });
      bgmInfo.textContent = '消音中 (演奏中)';
      bgmInfo.style.color = '#f43f5e';
    } catch (err) {
      if (myEpoch !== fadeEpoch) return;
      fadeDirection = null;
      recordFadeDiag({
        epoch: myEpoch,
        direction: 'out',
        event: 'error',
        timerBackend: durationMs === 0 ? 'immediate' : ((fadeTimerWorker && !fadeWorkerFailed) ? 'worker' : 'timeout'),
        elapsedMs: Math.max(0, Date.now() - startTime),
        stepGapMs: 0,
        durationMs,
        volumeMul: currentVolumeMul,
      });
      const kind = reportBgmError('フェードアウト', sourceName, err);
      if (kind === 'resource_not_found') {
        isBgmDucked = false;
        baseVolumeMul = null;
        currentVolumeMul = null;
        clearPendingBaseVolume();
      }
    }
  }

  async function fadeBgmIn(doneLabel, options) {
    const opts = options || {};
    const keepSuspendedUi = Boolean(opts.keepSuspendedUi);

    if (!isBgmDucked && fadeDirection !== 'out' && baseVolumeMul === null) return;

    const sourceName = OBS_CONFIG.bgmSource;
    cancelRecoveryRetryTimer();
    fadeEpoch += 1;
    cancelActiveFadeTimer();
    const myEpoch = fadeEpoch;
    isBgmDucked = false;

    // GetInputVolume 完了前の中断など、まだ基準音量が確定していない場合はここで終了
    if (typeof baseVolumeMul !== 'number' || !Number.isFinite(baseVolumeMul) || baseVolumeMul < 0) {
      fadeDirection = null;
      baseVolumeMul = null;
      currentVolumeMul = null;
      clearPendingBaseVolume();
      return;
    }

    if (!isObsConnected || !obs) {
      // 切断中は baseVolumeMul と localStorage 退避を保持し、再接続時に復帰させる (T5)
      fadeDirection = null;
      return;
    }

    const targetVol = baseVolumeMul;
    const startVol = (typeof currentVolumeMul === 'number' && Number.isFinite(currentVolumeMul))
      ? currentVolumeMul
      : 0;
    fadeDirection = 'in';

    if (!keepSuspendedUi && !isSuspended) {
      bgmInfo.textContent = 'フェードイン中 (復帰)';
      bgmInfo.style.color = '#38bdf8';
    }

    const durationMs = normalizeFadeDurationMs(OBS_CONFIG.fadeInMs, 'OBS_CONFIG.fadeInMs');
    const startTime = Date.now();
    let timerBackend = durationMs === 0
      ? 'immediate'
      : (ensureFadeTimerWorker() ? 'worker' : 'timeout');

    recordFadeDiag({
      epoch: myEpoch,
      direction: 'in',
      event: 'start',
      timerBackend,
      elapsedMs: 0,
      stepGapMs: 0,
      durationMs,
      volumeMul: startVol,
    });

    try {
      if (durationMs === 0) {
        if (myEpoch !== fadeEpoch || !isObsConnected || !obs) {
          recordFadeDiag({
            epoch: myEpoch,
            direction: 'in',
            event: 'cancel',
            timerBackend,
            elapsedMs: Math.max(0, Date.now() - startTime),
            stepGapMs: 0,
            durationMs,
            volumeMul: currentVolumeMul,
          });
          return;
        }
        await obs.call('SetInputVolume', {
          inputName: sourceName,
          inputVolumeMul: targetVol
        });
        if (myEpoch !== fadeEpoch) {
          recordFadeDiag({
            epoch: myEpoch,
            direction: 'in',
            event: 'cancel',
            timerBackend,
            elapsedMs: Math.max(0, Date.now() - startTime),
            stepGapMs: 0,
            durationMs,
            volumeMul: currentVolumeMul,
          });
          return;
        }
        currentVolumeMul = targetVol;
        recordFadeDiag({
          epoch: myEpoch,
          direction: 'in',
          event: 'step',
          timerBackend,
          elapsedMs: Math.max(0, Date.now() - startTime),
          stepGapMs: 0,
          durationMs,
          volumeMul: targetVol,
        });
      } else {
        const tickMs = Math.min(BGM_FADE_STEP_MS, durationMs);
        let lastStepTs = startTime;
        let isFirstStep = true;
        while (true) {
          if (myEpoch !== fadeEpoch || !isObsConnected || !obs) {
            recordFadeDiag({
              epoch: myEpoch,
              direction: 'in',
              event: 'cancel',
              timerBackend,
              elapsedMs: Math.max(0, Date.now() - startTime),
              stepGapMs: 0,
              durationMs,
              volumeMul: currentVolumeMul,
            });
            return;
          }
          const now = Date.now();
          const elapsedMs = Math.max(0, now - startTime);
          const stepGapMs = isFirstStep ? 0 : Math.max(0, now - lastStepTs);
          isFirstStep = false;
          lastStepTs = now;

          const effectiveElapsedMs = Math.min(durationMs, elapsedMs + tickMs);
          const progress = Math.min(1, effectiveElapsedMs / durationMs);
          const nextVol = (progress >= 1)
            ? targetVol
            : Math.max(0, startVol + (targetVol - startVol) * easeInOutCosine(progress));

          await obs.call('SetInputVolume', {
            inputName: sourceName,
            inputVolumeMul: nextVol
          });
          if (myEpoch !== fadeEpoch) {
            recordFadeDiag({
              epoch: myEpoch,
              direction: 'in',
              event: 'cancel',
              timerBackend,
              elapsedMs: Math.max(0, Date.now() - startTime),
              stepGapMs,
              durationMs,
              volumeMul: currentVolumeMul,
            });
            return;
          }
          currentVolumeMul = nextVol;
          timerBackend = (fadeTimerWorker && !fadeWorkerFailed) ? 'worker' : 'timeout';
          recordFadeDiag({
            epoch: myEpoch,
            direction: 'in',
            event: 'step',
            timerBackend,
            elapsedMs,
            stepGapMs,
            durationMs,
            volumeMul: nextVol,
          });
          if (progress >= 1) break;

          const remainingMs = Math.max(0, durationMs - effectiveElapsedMs);
          const sleepMs = Math.min(tickMs, remainingMs);
          await sleepFadeStep(sleepMs);
          if (myEpoch !== fadeEpoch) {
            recordFadeDiag({
              epoch: myEpoch,
              direction: 'in',
              event: 'cancel',
              timerBackend: (fadeTimerWorker && !fadeWorkerFailed) ? 'worker' : 'timeout',
              elapsedMs: Math.max(0, Date.now() - startTime),
              stepGapMs: 0,
              durationMs,
              volumeMul: currentVolumeMul,
            });
            return;
          }
        }
      }
      if (myEpoch !== fadeEpoch) return;
      fadeDirection = null;
      baseVolumeMul = null;
      currentVolumeMul = null;
      bgmFadeInRetryAfter = 0;
      clearPendingBaseVolume();
      recordFadeDiag({
        epoch: myEpoch,
        direction: 'in',
        event: 'complete',
        timerBackend: durationMs === 0 ? 'immediate' : ((fadeTimerWorker && !fadeWorkerFailed) ? 'worker' : 'timeout'),
        elapsedMs: Math.max(0, Date.now() - startTime),
        stepGapMs: 0,
        durationMs,
        volumeMul: targetVol,
      });
      if (!keepSuspendedUi && !isSuspended) {
        bgmInfo.textContent = doneLabel || '通常音量 (無音5秒検知)';
        bgmInfo.style.color = '#38bdf8';
      }
    } catch (err) {
      if (myEpoch !== fadeEpoch) return;
      fadeDirection = null;
      recordFadeDiag({
        epoch: myEpoch,
        direction: 'in',
        event: 'error',
        timerBackend: durationMs === 0 ? 'immediate' : ((fadeTimerWorker && !fadeWorkerFailed) ? 'worker' : 'timeout'),
        elapsedMs: Math.max(0, Date.now() - startTime),
        stepGapMs: 0,
        durationMs,
        volumeMul: currentVolumeMul,
      });
      const kind = reportBgmError('フェードイン', sourceName, err);
      if (kind === 'resource_not_found') {
        baseVolumeMul = null;
        currentVolumeMul = null;
        bgmFadeInRetryAfter = 0;
        clearPendingBaseVolume();
      } else {
        // 一時エラー時は消音固着を防ぐため isBgmDucked を戻し、クールダウン後に再試行 (T6)
        isBgmDucked = true;
        bgmFadeInRetryAfter = Date.now() + BGM_FADE_IN_RETRY_COOLDOWN_MS;
      }
    }
  }

  /* ========================================================
   * 音量メーター解析（停止中は完全スキップ）
   * ======================================================== */
  function handleVolumeMeters(data) {
    // ★ Sキーで停止中は音量監視を完全にスルー ★
    if (isSuspended) return;

    if (!data?.inputs || !Array.isArray(data.inputs)) return;

    const target = data.inputs.find(item => item.inputName === OBS_CONFIG.monitorAudioSource);
    if (!target?.inputLevelsMul) return;

    let maxPeak = 0;
    target.inputLevelsMul.forEach(ch => {
      if (Array.isArray(ch) && ch.length > 0) {
        const peak = ch.at(0);
        if (peak > maxPeak) maxPeak = peak;
      }
    });

    const currentDb = maxPeak > 0 ? (20 * Math.log10(maxPeak)) : -100;
    const now = Date.now();

    if (currentDb > OBS_CONFIG.silenceDbThreshold) {
      lastSoundTime = now;
      meterInfo.textContent = `${currentDb.toFixed(1)} dB (発音中)`;
      meterInfo.style.color = '#4ade80';
    } else {
      const silenceDurationMs = now - lastSoundTime;
      const silenceSeconds = (silenceDurationMs / 1000).toFixed(1);

      meterInfo.textContent = `${currentDb.toFixed(1)} dB (無音: ${silenceSeconds}s)`;
      meterInfo.style.color = '#a78bfa';

      if (
        isBgmDucked &&
        fadeDirection !== 'in' &&
        silenceDurationMs >= OBS_CONFIG.silenceDuration &&
        now >= bgmFadeInRetryAfter
      ) {
        fadeBgmIn('通常音量 (無音5秒検知)');
      }
    }
  }

  /* ========================================================
   * MIDI演奏検知（停止中は完全スキップ）
   * ======================================================== */
  function onNoteTriggered() {
    if (isSuspended) return;

    const now = Date.now();
    noteTimestamps.push(now);
    noteTimestamps = noteTimestamps.filter(t => now - t <= 5000);

    if (noteTimestamps.length >= 5 && !isBgmDucked && fadeDirection !== 'out') {
      lastSoundTime = now;
      fadeBgmOut();
    }
  }

  /* ========================================================
   * 88鍵盤のDOM生成 & マッピング
   * ======================================================== */
  const keyElements = new Map();
  const START_NOTE = 21;  // A0
  const END_NOTE = 108;   // C8
  const TOTAL_WHITE_KEYS = 52;

  function isBlackNote(note) {
    const n = note % 12;
    return n === 1 || n === 3 || n === 6 || n === 8 || n === 10;
  }

  function getBlackKeyOffsetRatio(note) {
    const n = note % 12;
    if (n === 1) return -0.13;
    if (n === 3) return  0.13;
    if (n === 6) return -0.14;
    if (n === 8) return -0.01;
    if (n === 10) return 0.14;
    return 0;
  }

  let whiteKeyIndex = 0;
  const oneWhiteKeyPercent = 100 / TOTAL_WHITE_KEYS;

  for (let note = START_NOTE; note <= END_NOTE; note++) {
    if (!isBlackNote(note)) {
      const key = document.createElement('div');
      key.className = 'key-white';
      key.dataset.note = note;
      whiteKeysContainer.appendChild(key);
      keyElements.set(note, key);
      whiteKeyIndex++;
    } else {
      const key = document.createElement('div');
      key.className = 'key-black';
      key.dataset.note = note;

      const offsetRatio = getBlackKeyOffsetRatio(note);
      const leftPercent = (whiteKeyIndex + offsetRatio) * oneWhiteKeyPercent;
      key.style.left = `${leftPercent}%`;

      blackKeysContainer.appendChild(key);
      keyElements.set(note, key);
    }
  }

  /* ========================================================
   * ★ OBS ブラウザソース (viewer.html) へのリアルタイム同期送信 ★
   * ======================================================== */
  function emitMidiViewEvent(payload) {
    const eventData = Object.assign({ type: 'KEYBOARD_MIDI' }, payload);

    // 1. OBS WebSocket (BroadcastCustomEvent) 経由で OBS ブラウザソースへ即時送信
    if (isObsConnected && obs) {
      obs.call('BroadcastCustomEvent', { eventData }).catch(() => {});
    }

    // 2. BroadcastChannel でも送信（同一ブラウザ確認用）
    if (midiBroadcastChannel) {
      try {
        midiBroadcastChannel.postMessage(eventData);
      } catch (e) {}
    }
  }

  function noteOn(noteNumber) {
    if (isSuspended) return; // 停止中は光らせない
    const el = keyElements.get(noteNumber);
    if (el) el.classList.add('active');
    emitMidiViewEvent({ action: 'noteOn', note: noteNumber });
    onNoteTriggered();
  }

  function noteOff(noteNumber) {
    if (isSuspended) return;
    const el = keyElements.get(noteNumber);
    if (el) el.classList.remove('active');
    emitMidiViewEvent({ action: 'noteOff', note: noteNumber });
  }

  function allNotesOff() {
    keyElements.forEach(el => el.classList.remove('active'));
    emitMidiViewEvent({ action: 'allNotesOff' });
  }

  // マウスクリックでもテスト発火できるように対応（実機オフ時の動作確認用）
  keyElements.forEach((el, note) => {
    el.addEventListener('mousedown', (e) => {
      e.preventDefault();
      noteMonitor.textContent = `▶ Test NoteOn: ${note}`;
      noteOn(note);
    });
    el.addEventListener('mouseup', () => {
      noteMonitor.textContent = `■ Test NoteOff: ${note}`;
      noteOff(note);
    });
    el.addEventListener('mouseleave', () => {
      if (el.classList.contains('active')) {
        noteOff(note);
      }
    });
  });

  /* ========================================================
   * MIDIメッセージ受信ハンドラ（停止中は無視）
   * ======================================================== */
  function handleMIDIMessage(event) {
    // ★ Sキーで停止中はMIDI処理を完全スルー ★
    if (isSuspended) return;

    if (!event.data || event.data.length < 2) return;

    const statusByte = event.data.at(0);
    const data1 = event.data.at(1);
    const data2 = event.data.length > 2 ? event.data.at(2) : 0;
    const messageType = statusByte & 0xF0;

    if (messageType === 0x90 && data2 > 0) {
      noteMonitor.textContent = `▶ NoteOn: ${data1} (Vel: ${data2})`;
      noteOn(data1);
      return;
    }

    if (messageType === 0x80 || (messageType === 0x90 && data2 === 0)) {
      noteMonitor.textContent = `■ NoteOff: ${data1}`;
      noteOff(data1);
      return;
    }

    if (messageType === 0xC0) {
      noteMonitor.textContent = `🔄 ProgramChange: ${data1} (全消灯)`;
      allNotesOff();
      return;
    }

    if (messageType === 0xB0) {
      if (data1 === 120 || data1 === 123 || data1 === 121) {
        noteMonitor.textContent = `🛑 Reset: CC${data1} (全消灯)`;
        allNotesOff();
      }
    }
  }

  /* ========================================================
   * Web MIDI 接続
   * ======================================================== */
  function onMIDISuccess(midiAccess) {
    const inputs = Array.from(midiAccess.inputs.values());

    if (inputs.length === 0) {
      midiInfo.textContent = '機器未検出';
    } else {
      midiInfo.textContent = `接続中 (${inputs.length}ポート)`;
      midiInfo.className = 'status-ok';
      inputs.forEach(input => {
        input.onmidimessage = handleMIDIMessage;
      });
    }

    midiAccess.onstatechange = (e) => {
      if (e.port.type === 'input') onMIDISuccess(midiAccess);
    };
  }

  function onMIDIFailure(err) {
    midiInfo.textContent = 'アクセスエラー';
  }

  if (navigator.requestMIDIAccess) {
    navigator.requestMIDIAccess({ sysex: false }).then(onMIDISuccess, onMIDIFailure);
  } else {
    midiInfo.textContent = '非対応ブラウザ';
  }

  connectOBS();

  /* ========================================================
   * ローカルサーバー死活監視ハートビート送信 (4秒周期)
   * ======================================================== */
  function sendKeyboardHeartbeat() {
    const apiBase = (window.OBSWidgetsEnv && typeof window.OBSWidgetsEnv.API_BASE === 'string')
      ? window.OBSWidgetsEnv.API_BASE
      : ((location.protocol === 'http:' || location.protocol === 'https:')
        ? ''
        : 'http://localhost:8080');
    const hbUrl = `${apiBase}/api/heartbeat?client=keyboard`;
    fetch(hbUrl, { cache: 'no-store' }).catch(() => {});
  }
  setInterval(sendKeyboardHeartbeat, 4000);
  sendKeyboardHeartbeat();

})();

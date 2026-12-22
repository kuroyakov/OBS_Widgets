/**
 * OBS Widgets 共通環境・定数定義モジュール (/shared/env-config.js)
 * - 接続先ホストの自動判別（Mac ローカル / iPad Safari LAN 経由の HTTP/HTTPS サーバー配信に対応。file:// 単独運用は非サポート）
 * - OBS WebSocket 接続情報・シーン名・ソース名・BroadcastChannel 名の一元管理
 * - Git管理ファイルには機密情報（実パスワード等）をハードコードせず、env-config.local.js または /api/config から解決
 * - OBS CEF のメインスレッドフリーズを防止するため、同期 XMLHttpRequest (async=false) を使用せず非同期で補完
 */
(() => {
  'use strict';

  const localEnv = (typeof window !== 'undefined' && window.OBS_LOCAL_ENV) || {};
  const serverCfg = (typeof window !== 'undefined' && window.OBS_SERVER_CONFIG) || {};

  const WS_HOST = localEnv.WS_HOST || ((typeof location !== 'undefined' && location.hostname && location.hostname !== '')
    ? location.hostname
    : 'localhost');

  let OBS_DEFAULT_PORT = localEnv.OBS_DEFAULT_PORT || 4455;

  const OBS_DEFAULT_ADDRESS = `ws://${WS_HOST}:${OBS_DEFAULT_PORT}`;

  // アクセス元（Macローカル or iPad等LAN経由）に応じた最適なフォールバック順序
  // ※ iPad (LAN経由) の場合は 127.0.0.1 / localhost は iPad 自身を指してしまうため絶対に候補に含めず、
  //    現在アクセス中のホスト名と Mac の有効な LAN IP (有線 en0 / Wi-Fi en1 等) のみを候補にする。
  // ※ KeyboardVisualizer/keyboard.html（20Hz InputVolumeMeters 専用直接接続）等で参照される。
  const isLocalHost = (WS_HOST === 'localhost' || WS_HOST === '127.0.0.1' || WS_HOST === '::1');
  const serverLanAddrs = Array.isArray(serverCfg.lan_ips)
    ? serverCfg.lan_ips.map(ip => `ws://${ip}:${OBS_DEFAULT_PORT}`)
    : [];

  const OBS_FALLBACK_ADDRESSES = isLocalHost
    ? [`ws://127.0.0.1:${OBS_DEFAULT_PORT}`, `ws://localhost:${OBS_DEFAULT_PORT}`]
    : Array.from(new Set([
        OBS_DEFAULT_ADDRESS,
        ...serverLanAddrs
      ]));

  // OBS WebSocket パスワード（Git管理上は空文字。ローカルは env-config.local.js / twitch_config.json / localStorage から自動反映）
  const OBS_DEFAULT_PASSWORD = localEnv.OBS_DEFAULT_PASSWORD
    || serverCfg.obs_password
    || (typeof localStorage !== 'undefined' && localStorage.getItem('obs_password'))
    || '';

  function resolveServerPort(raw) {
    if (raw === undefined || raw === null || raw === '') return 8080;
    const str = String(raw).trim();
    if (!str) return 8080;
    if (/^[0-9]+$/.test(str)) {
      const n = Number(str);
      if (Number.isInteger(n) && n >= 1 && n <= 65535) return n;
    }
    console.warn(`[env-config] Invalid OBS_LOCAL_ENV.SERVER_PORT (${raw}); falling back to 8080`);
    return 8080;
  }

  const SERVER_PORT = resolveServerPort(localEnv.SERVER_PORT);

  const isFilePage = (typeof location !== 'undefined' && location.protocol === 'file:');
  const API_BASE = '';

  const VOICEVOX_DIRECT_URL = 'http://127.0.0.1:50021';

  const PNGTUBER_SOURCE_NAME = localEnv.PNGTUBER_SOURCE_NAME
    || serverCfg.pngtuber_source_name
    || 'pngtuber';

  // シーン名・ソース名・フィルタ名の既定値。自分の OBS 構成に合わせて
  // env-config.local.js の OBS_LOCAL_ENV で同名キーを指定すると上書きできます。
  const OBS_SCENE_NAMES = Object.assign({
    starting:     'Starting',
    liveMain:     'Live Main',
    liveChat:     'Live Chat',
    ending:       'Ending',
    intermission: ''
  }, localEnv.OBS_SCENE_NAMES || {});

  const OBS_MEDIA_SOURCES = Object.assign({
    intro: 'Intro BGM',
    bgm:   'BGM',
    keyboardBgm: 'BGM',
    outro: 'Outro BGM',
    keyboardVisualizer: 'KeyboardVisualizer',
    pngtuber: PNGTUBER_SOURCE_NAME
  }, localEnv.OBS_MEDIA_SOURCES || {});

  const OBS_FILTER_NAMES = Object.assign({
    introMove:  'Move Value',
    bgmFadeIn:  'Fade In',
    bgmFadeOut: 'Fade Out'
  }, localEnv.OBS_FILTER_NAMES || {});

  const OBS_AUDIO_SOURCES = Object.assign({
    desktop: 'Desktop Audio'
  }, localEnv.OBS_AUDIO_SOURCES || {});

  const DEFAULT_KEYBOARD_BGM_FADE_MS = 1200;
  const MIN_KEYBOARD_BGM_FADE_MS = 0;
  const MAX_KEYBOARD_BGM_FADE_MS = 10000;

  function resolveKeyboardBgmFadeMs(raw, keyName) {
    if (raw === undefined || raw === null) return DEFAULT_KEYBOARD_BGM_FADE_MS;
    if (
      typeof raw === 'number' &&
      Number.isInteger(raw) &&
      raw >= MIN_KEYBOARD_BGM_FADE_MS &&
      raw <= MAX_KEYBOARD_BGM_FADE_MS
    ) {
      return raw;
    }
    try {
      console.warn(`[env-config] Invalid ${keyName} (${raw}); falling back to ${DEFAULT_KEYBOARD_BGM_FADE_MS}`);
    } catch (_) {}
    return DEFAULT_KEYBOARD_BGM_FADE_MS;
  }

  const hasExplicitLocalFadeOut = Object.prototype.hasOwnProperty.call(localEnv, 'KEYBOARD_BGM_FADE_OUT_MS');
  const hasExplicitLocalFadeIn = Object.prototype.hasOwnProperty.call(localEnv, 'KEYBOARD_BGM_FADE_IN_MS');
  const KEYBOARD_BGM_FADE_OUT_MS = resolveKeyboardBgmFadeMs(
    hasExplicitLocalFadeOut ? localEnv.KEYBOARD_BGM_FADE_OUT_MS : serverCfg.keyboard_bgm_fade_out_ms,
    'KEYBOARD_BGM_FADE_OUT_MS'
  );
  const KEYBOARD_BGM_FADE_IN_MS = resolveKeyboardBgmFadeMs(
    hasExplicitLocalFadeIn ? localEnv.KEYBOARD_BGM_FADE_IN_MS : serverCfg.keyboard_bgm_fade_in_ms,
    'KEYBOARD_BGM_FADE_IN_MS'
  );

  const BROADCAST_CHANNELS = {
    ticker:        'stream_ticker_broadcast_v1',
    commentViewer: 'obs_widgets_comment_viewer_v1',
    twitchAuth:    'obs_widgets_twitch_auth_v1',
    keyboardMidi:  'keyboard_visualizer_channel_v1',
    pngtuber:      'pngtuber'
  };

  function isSafeHttpUrl(url) {
    return typeof url === 'string' && /^https?:\/\//i.test(url.trim());
  }

  function isPlainObject(val) {
    return Boolean(val) && typeof val === 'object' && !Array.isArray(val);
  }

  function mergeObsNames(target, serverMap, localMap) {
    if (!isPlainObject(serverMap)) return;
    const explicitLocal = isPlainObject(localMap) ? localMap : {};
    for (const key of Object.keys(serverMap)) {
      if (key === '__proto__' || key === 'constructor' || key === 'prototype') continue;
      if (Object.prototype.hasOwnProperty.call(explicitLocal, key)) continue;
      const val = serverMap[key];
      if (typeof val === 'string') {
        target[key] = val;
      }
    }
  }

  const CONFIG_FETCH_TIMEOUT_MS = (
    typeof localEnv.CONFIG_FETCH_TIMEOUT_MS === 'number' &&
    Number.isFinite(localEnv.CONFIG_FETCH_TIMEOUT_MS) &&
    localEnv.CONFIG_FETCH_TIMEOUT_MS > 0
  ) ? localEnv.CONFIG_FETCH_TIMEOUT_MS : 5000;

  const configMetrics = (typeof window !== 'undefined' && isPlainObject(window.__obsWidgetsConfigMetrics))
    ? window.__obsWidgetsConfigMetrics
    : {
        attempts: 0,
        failures: 0,
        timeouts: 0,
        lastStatus: null,
        lastError: null,
        lastDurationMs: null,
        lastAttemptAt: null,
      };
  if (typeof window !== 'undefined') {
    window.__obsWidgetsConfigMetrics = configMetrics;
  }

  let resolveConfigReady = () => {};
  const configReady = new Promise((resolve) => {
    resolveConfigReady = resolve;
  });

  window.OBSWidgetsEnv = {
    WS_HOST,
    OBS_DEFAULT_PORT,
    OBS_DEFAULT_ADDRESS,
    OBS_FALLBACK_ADDRESSES,
    OBS_DEFAULT_PASSWORD,
    SERVER_PORT,
    API_BASE,
    VOICEVOX_DIRECT_URL,
    PNGTUBER_SOURCE_NAME,
    OBS_SCENE_NAMES,
    OBS_MEDIA_SOURCES,
    OBS_FILTER_NAMES,
    OBS_AUDIO_SOURCES,
    KEYBOARD_BGM_FADE_OUT_MS,
    KEYBOARD_BGM_FADE_IN_MS,
    BROADCAST_CHANNELS,
    isSafeHttpUrl,
    configReady,
    configStatus: null,
    configError: null,
    configMetrics
  };

  // 非同期で /api/config からサーバー設定・LAN IP一覧を補完（CEFメインスレッドを一切ブロックしない）
  // タイムアウト (既定 5000ms) と失敗理由を記録し、ハングを防止・可視化する (Issue #197)
  if (isFilePage) {
    const errObj = {
      reason: 'unsupported_origin',
      message: 'file:// 単独運用はサポートされていません。統合サーバー経由（http://localhost:<PORT>/... または https://<host>:8443/...）で開いてください。',
      durationMs: 0,
    };
    window.OBSWidgetsEnv.configStatus = 'unsupported';
    window.OBSWidgetsEnv.configError = errObj;
    configMetrics.lastStatus = 'unsupported';
    configMetrics.lastError = errObj;
    try {
      console.error(`[env-config] ${errObj.message}`);
    } catch (_) {}
    resolveConfigReady(null);
  } else if (typeof window !== 'undefined' && typeof fetch === 'function') {
    const apiUrl = `${API_BASE}/api/config`;
    const doFetch = (typeof window.authFetch === 'function') ? window.authFetch : fetch;
    const startedAt = Date.now();
    configMetrics.attempts += 1;
    configMetrics.lastAttemptAt = startedAt;

    const ac = (typeof AbortController === 'function') ? new AbortController() : null;
    let didTimeout = false;
    let timeoutId = null;
    if (ac && typeof setTimeout === 'function') {
      timeoutId = setTimeout(() => {
        didTimeout = true;
        try { ac.abort(); } catch (_) {}
      }, CONFIG_FETCH_TIMEOUT_MS);
    }

    const recordFailure = (statusName, detail) => {
      const durationMs = Math.max(0, Date.now() - startedAt);
      const errObj = Object.assign({ durationMs }, detail || {});
      window.OBSWidgetsEnv.configStatus = statusName;
      window.OBSWidgetsEnv.configError = errObj;
      configMetrics.failures += 1;
      if (statusName === 'timeout') {
        configMetrics.timeouts += 1;
      }
      configMetrics.lastStatus = statusName;
      configMetrics.lastDurationMs = durationMs;
      configMetrics.lastError = errObj;
      try {
        console.warn(`[env-config] /api/config ${statusName}: ${errObj.message || errObj.reason || 'failed'}`);
      } catch (_) {}
    };

    const fetchOpts = { cache: 'no-store' };
    if (ac) fetchOpts.signal = ac.signal;

    doFetch(apiUrl, fetchOpts)
      .then(res => {
        if (res && (res.status === 401 || res.status === 403)) {
          recordFailure('unauthorized', {
            reason: 'unauthorized',
            status: res.status,
            message: `HTTP ${res.status}`,
          });
          return null;
        }
        if (!res || !res.ok) {
          const status = res ? Number(res.status || 0) : 0;
          recordFailure('error', {
            reason: 'http_error',
            status,
            message: status ? `HTTP ${status}` : 'empty response',
          });
          return null;
        }
        return res.json().catch(() => {
          recordFailure('error', {
            reason: 'invalid_json',
            status: res.status,
            message: 'failed to parse JSON response',
          });
          return null;
        });
      })
      .then(sData => {
        if (!sData || typeof sData !== 'object') {
          if (window.OBSWidgetsEnv.configStatus === null) {
            recordFailure('error', {
              reason: 'invalid_payload',
              message: 'empty or non-object config payload',
            });
          }
          return;
        }
        const hasAuthObsNames =
          isPlainObject(sData.obs_scene_names) ||
          isPlainObject(sData.obs_media_sources) ||
          isPlainObject(sData.obs_filter_names) ||
          isPlainObject(sData.obs_audio_sources);
        window.OBSWidgetsEnv.configStatus = hasAuthObsNames ? 'ok' : 'unauthorized';
        window.OBSWidgetsEnv.configError = null;
        configMetrics.lastStatus = window.OBSWidgetsEnv.configStatus;
        configMetrics.lastDurationMs = Math.max(0, Date.now() - startedAt);
        configMetrics.lastError = null;

        window.OBS_SERVER_CONFIG = sData;
        window.OBS_LOCAL_ENV = window.OBS_LOCAL_ENV || {};
        if (sData.obs_password && !window.OBS_LOCAL_ENV.OBS_DEFAULT_PASSWORD) {
          window.OBS_LOCAL_ENV.OBS_DEFAULT_PASSWORD = sData.obs_password;
          window.OBSWidgetsEnv.OBS_DEFAULT_PASSWORD = sData.obs_password;
        }
        if (
          !localEnv.OBS_DEFAULT_PORT &&
          typeof sData.obs_ws_port === 'number' &&
          Number.isInteger(sData.obs_ws_port) &&
          sData.obs_ws_port >= 1 &&
          sData.obs_ws_port <= 65535 &&
          sData.obs_ws_port !== OBS_DEFAULT_PORT
        ) {
          OBS_DEFAULT_PORT = sData.obs_ws_port;
          window.OBSWidgetsEnv.OBS_DEFAULT_PORT = OBS_DEFAULT_PORT;
          const nextDefaultAddr = `ws://${WS_HOST}:${OBS_DEFAULT_PORT}`;
          window.OBSWidgetsEnv.OBS_DEFAULT_ADDRESS = nextDefaultAddr;
          const nextFallbacks = isLocalHost
            ? [`ws://127.0.0.1:${OBS_DEFAULT_PORT}`, `ws://localhost:${OBS_DEFAULT_PORT}`]
            : [nextDefaultAddr];
          OBS_FALLBACK_ADDRESSES.splice(0, OBS_FALLBACK_ADDRESSES.length, ...nextFallbacks);
        }
        if (sData.channel_name && !window.OBS_LOCAL_ENV.TWITCH_CHANNEL) {
          window.OBS_LOCAL_ENV.TWITCH_CHANNEL = sData.channel_name;
        }
        const resolvedStreamerName = sData.streamer_name || sData.channel_name;
        if (resolvedStreamerName && !window.OBS_LOCAL_ENV.STREAMER_NAME) {
          window.OBS_LOCAL_ENV.STREAMER_NAME = resolvedStreamerName;
        }
        if (sData.pngtuber_source_name && !window.OBS_LOCAL_ENV.PNGTUBER_SOURCE_NAME) {
          window.OBS_LOCAL_ENV.PNGTUBER_SOURCE_NAME = sData.pngtuber_source_name;
          window.OBSWidgetsEnv.PNGTUBER_SOURCE_NAME = sData.pngtuber_source_name;
          const explicitLocalMedia = window.OBS_LOCAL_ENV.OBS_MEDIA_SOURCES || localEnv.OBS_MEDIA_SOURCES;
          const hasLocalPng = isPlainObject(explicitLocalMedia) && Object.prototype.hasOwnProperty.call(explicitLocalMedia, 'pngtuber');
          const hasServerPng = isPlainObject(sData.obs_media_sources) && Object.prototype.hasOwnProperty.call(sData.obs_media_sources, 'pngtuber');
          if (!hasLocalPng && !hasServerPng) {
            OBS_MEDIA_SOURCES.pngtuber = sData.pngtuber_source_name;
          }
        }
        mergeObsNames(
          OBS_SCENE_NAMES,
          sData.obs_scene_names,
          window.OBS_LOCAL_ENV.OBS_SCENE_NAMES || localEnv.OBS_SCENE_NAMES
        );
        mergeObsNames(
          OBS_MEDIA_SOURCES,
          sData.obs_media_sources,
          window.OBS_LOCAL_ENV.OBS_MEDIA_SOURCES || localEnv.OBS_MEDIA_SOURCES
        );
        mergeObsNames(
          OBS_FILTER_NAMES,
          sData.obs_filter_names,
          window.OBS_LOCAL_ENV.OBS_FILTER_NAMES || localEnv.OBS_FILTER_NAMES
        );
        mergeObsNames(
          OBS_AUDIO_SOURCES,
          sData.obs_audio_sources,
          window.OBS_LOCAL_ENV.OBS_AUDIO_SOURCES || localEnv.OBS_AUDIO_SOURCES
        );
        if (
          !hasExplicitLocalFadeOut &&
          !Object.prototype.hasOwnProperty.call(window.OBS_LOCAL_ENV, 'KEYBOARD_BGM_FADE_OUT_MS') &&
          Object.prototype.hasOwnProperty.call(sData, 'keyboard_bgm_fade_out_ms')
        ) {
          window.OBSWidgetsEnv.KEYBOARD_BGM_FADE_OUT_MS = resolveKeyboardBgmFadeMs(
            sData.keyboard_bgm_fade_out_ms,
            'keyboard_bgm_fade_out_ms'
          );
        }
        if (
          !hasExplicitLocalFadeIn &&
          !Object.prototype.hasOwnProperty.call(window.OBS_LOCAL_ENV, 'KEYBOARD_BGM_FADE_IN_MS') &&
          Object.prototype.hasOwnProperty.call(sData, 'keyboard_bgm_fade_in_ms')
        ) {
          window.OBSWidgetsEnv.KEYBOARD_BGM_FADE_IN_MS = resolveKeyboardBgmFadeMs(
            sData.keyboard_bgm_fade_in_ms,
            'keyboard_bgm_fade_in_ms'
          );
        }
        if (!isLocalHost && Array.isArray(sData.lan_ips)) {
          for (const ip of sData.lan_ips) {
            const candidate = `ws://${ip}:${OBS_DEFAULT_PORT}`;
            if (ip && !OBS_FALLBACK_ADDRESSES.includes(candidate)) {
              OBS_FALLBACK_ADDRESSES.push(candidate);
            }
          }
        }
      })
      .catch((err) => {
        if (didTimeout || (err && err.name === 'AbortError')) {
          recordFailure('timeout', {
            reason: 'timeout',
            timeoutMs: CONFIG_FETCH_TIMEOUT_MS,
            message: `timed out after ${CONFIG_FETCH_TIMEOUT_MS}ms`,
          });
        } else {
          recordFailure('error', {
            reason: 'network_error',
            message: (err && err.message) ? String(err.message) : 'network error',
          });
        }
      })
      .finally(() => {
        if (timeoutId !== null && typeof clearTimeout === 'function') {
          clearTimeout(timeoutId);
          timeoutId = null;
        }
        resolveConfigReady(window.OBS_SERVER_CONFIG || null);
      });
  } else {
    resolveConfigReady(null);
  }
})();

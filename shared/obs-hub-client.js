/**
 * OBS WebSocket Hub フロントエンド共通クライアント (/shared/obs-hub-client.js, Issue #192 Phase 1)
 * - GET /api/obs/hub/stream (SSE) 購読・snapshot 初期同期・差分イベント配信
 * - Phase 1 のブラウザ SSE (EventSource) は localhost / OBS CEF 環境限定
 *   （EventSource は X-Widget-Token ヘッダを付与できないため、LAN / iPad Safari からの SSE は Phase 2a/2c へ移管。
 *   対象外環境では無限再接続を行わず理由を明示して非回復フォールバックを通知する）
 * - 接続世代 epoch / 連番 seq 検証およびサーバー再起動後の再アンカー同期 (T1 / ST-3)
 * - await 前 epoch 採番と UI 無効化カウンタ分離 (hubConnected vs inFlightCount, ST-3)
 * - 初期ロード失敗→復帰 (ST-1) / corrupt→修復→復帰 (ST-2) でのエラー・ローディング非残留
 * - 指数バックオフ自動再接続および利用不可・連続失敗時のフォールバック通知
 */
(() => {
  'use strict';

  const env = (typeof window !== 'undefined' && window.OBSWidgetsEnv) || {};
  const localEnv = (typeof window !== 'undefined' && window.OBS_LOCAL_ENV) || {};

  function resolveFallbackPort() {
    const raw = localEnv.SERVER_PORT;
    if (raw !== undefined && raw !== null && /^[0-9]+$/.test(String(raw).trim())) {
      const n = Number(raw);
      if (Number.isInteger(n) && n >= 1 && n <= 65535) return n;
    }
    return 8080;
  }

  function resolveDefaultApiBase() {
    if (typeof env.API_BASE === 'string') return env.API_BASE;
    if (typeof location !== 'undefined' && (location.protocol === 'http:' || location.protocol === 'https:')) {
      return '';
    }
    return `http://localhost:${resolveFallbackPort()}`;
  }

  function isPlainObject(val) {
    return Boolean(val) && typeof val === 'object' && !Array.isArray(val);
  }

  function isNonNegativeInt(val) {
    return typeof val === 'number' && Number.isInteger(val) && val >= 0;
  }

  function safeParseJson(raw) {
    if (typeof raw !== 'string') return null;
    try {
      const parsed = JSON.parse(raw);
      return isPlainObject(parsed) ? parsed : null;
    } catch (_) {
      return null;
    }
  }

  function isLocalhostHostname(hostname) {
    if (typeof hostname !== 'string') return false;
    const h = hostname.trim().toLowerCase();
    return (
      h === 'localhost' ||
      h === '::1' ||
      h === '[::1]' ||
      /^127(?:\.\d{1,3}){3}$/.test(h)
    );
  }

  function extractHostnameFromBase(baseUrl) {
    if (typeof baseUrl !== 'string' || !baseUrl.trim()) return '';
    const trimmed = baseUrl.trim();
    if (typeof URL === 'function') {
      try {
        return new URL(trimmed).hostname || '';
      } catch (_) {}
    }
    const m = trimmed.match(/^https?:\/\/(\[[^\]]+\]|[^/:?#]+)/i);
    return m ? m[1] : '';
  }

  function isLocalhostEnvironment(apiBase) {
    const baseHost = extractHostnameFromBase(apiBase);
    if (baseHost) {
      return isLocalhostHostname(baseHost);
    }
    if (
      typeof location !== 'undefined' &&
      location &&
      (location.protocol === 'http:' || location.protocol === 'https:')
    ) {
      const locHost =
        (typeof location.hostname === 'string' && location.hostname.trim()) ||
        (typeof location.host === 'string' ? location.host.replace(/:\d+$/, '').trim() : '');
      if (locHost) {
        return isLocalhostHostname(locHost);
      }
    }
    return true;
  }

  function createObsHubClient({
    apiBase = resolveDefaultApiBase(),
    events = null,
    reconnectBaseMs = 1000,
    reconnectMaxMs = 10000,
    fallbackThreshold = 3,
    allowFileOrigin = false,
    allowNonLocalhost = false,
    EventSourceImpl = null,
    fetchImpl = null,
    onSnapshot = null,
    onStateChange = null,
    onSceneChanged = null,
    onSceneListChanged = null,
    onStreamStateChanged = null,
    onCustomEvent = null,
    onObsEvent = null,
    onError = null,
    onFallback = null,
    onUiStateChange = null,
  } = {}) {
    const baseReconnectMs = Math.max(10, Number(reconnectBaseMs) || 1000);
    const maxReconnectMs = Math.max(baseReconnectMs, Number(reconnectMaxMs) || 10000);
    const maxFailuresBeforeFallback = Math.max(1, Number(fallbackThreshold) || 3);

    let eventSource = null;
    let reconnectTimer = null;
    let stopped = true;

    // ST-3: await / I/O 開始前に進めるクライアント世代
    let connectionEpoch = 0;
    let stateFetchEpoch = 0;

    // サーバー側の世代・連番管理（SSE 再接続後の初回 snapshot でサーバー再起動も安全に再アンカー）
    let lastServerEpoch = -1;
    let lastServerSeq = -1;
    let awaitingFreshSnapshot = true;

    // ST-1 / ST-2 / ST-3: 接続状態と操作中カウンタを独立分離
    let sseConnected = false;
    let hubState = 'disconnected';
    let loading = false;
    let initialized = false;
    let inFlightCount = 0;
    let lastError = null;
    let lastSnapshot = null;
    let consecutiveFailures = 0;
    let fallbackNotified = false;

    function getEventSourceCtor() {
      if (typeof EventSourceImpl === 'function') return EventSourceImpl;
      if (typeof EventSource === 'function') return EventSource;
      return null;
    }

    function getFetchFn() {
      if (typeof fetchImpl === 'function') return fetchImpl;
      if (typeof window !== 'undefined' && typeof window.authFetch === 'function') {
        return window.authFetch;
      }
      if (typeof fetch === 'function') return fetch;
      return null;
    }

    function buildStreamUrl() {
      const base = `${apiBase}/api/obs/hub/stream`;
      if (Array.isArray(events) && events.length > 0) {
        const cleaned = events
          .filter((e) => typeof e === 'string' && e.trim() !== '')
          .map((e) => e.trim());
        if (cleaned.length > 0) {
          return `${base}?events=${encodeURIComponent(cleaned.join(','))}`;
        }
      }
      return base;
    }

    function getUiState() {
      const hubConnected = Boolean(sseConnected && hubState === 'connected');
      return {
        hubConnected,
        sseConnected: Boolean(sseConnected),
        hubState,
        loading: Boolean(loading),
        initialized: Boolean(initialized),
        inFlightCount,
        controlsDisabled: !hubConnected || inFlightCount > 0,
        lastError: lastError ? Object.assign({}, lastError) : null,
        serverEpoch: lastServerEpoch,
        serverSeq: lastServerSeq,
        connectionEpoch,
      };
    }

    function emitUiState() {
      if (typeof onUiStateChange === 'function') {
        try {
          onUiStateChange(getUiState());
        } catch (_) {}
      }
    }

    function emitError(errInfo) {
      if (typeof onError === 'function') {
        try {
          onError(errInfo);
        } catch (_) {}
      }
    }

    function emitFallback(info) {
      if (fallbackNotified) return;
      fallbackNotified = true;
      if (typeof onFallback === 'function') {
        try {
          onFallback(info);
        } catch (_) {}
      }
    }

    function clearReconnectTimer() {
      if (reconnectTimer !== null) {
        clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
    }

    function closeEventSource() {
      if (eventSource) {
        try {
          eventSource.onopen = null;
          eventSource.onerror = null;
        } catch (_) {}
        try {
          eventSource.close();
        } catch (_) {}
        eventSource = null;
      }
    }

    function acceptServerVersion(epoch, seq, { isSnapshot = false } = {}) {
      if (!isNonNegativeInt(epoch) || !isNonNegativeInt(seq)) {
        return false;
      }
      if (isSnapshot && awaitingFreshSnapshot) {
        lastServerEpoch = epoch;
        lastServerSeq = seq;
        awaitingFreshSnapshot = false;
        return true;
      }
      if (epoch < lastServerEpoch) {
        return false;
      }
      if (epoch > lastServerEpoch) {
        lastServerEpoch = epoch;
        lastServerSeq = seq;
        return true;
      }
      // 同一 epoch 内
      if (isSnapshot) {
        if (seq < lastServerSeq) return false;
        lastServerSeq = seq;
        return true;
      }
      if (seq <= lastServerSeq) {
        return false;
      }
      lastServerSeq = seq;
      return true;
    }

    function applySnapshot(snap, { fromFetch = false } = {}) {
      if (!isPlainObject(snap)) return false;
      if (!acceptServerVersion(snap.epoch, snap.seq, { isSnapshot: true })) {
        return false;
      }

      const nextState = typeof snap.state === 'string' && snap.state ? snap.state : 'disconnected';
      const prevState = hubState;
      hubState = nextState;
      lastSnapshot = snap;
      initialized = true;
      loading = false;

      if (!fromFetch) {
        sseConnected = true;
        consecutiveFailures = 0;
        fallbackNotified = false;
      }

      // ST-1 / ST-2: connected 復帰時は過去エラー (auth_failed / config_corrupt / sse_error 等) を完全クリア
      if (hubState === 'connected') {
        lastError = null;
      } else if (isPlainObject(snap.last_error)) {
        lastError = Object.assign({}, snap.last_error);
      } else if (
        hubState === 'stopped' ||
        hubState === 'connecting' ||
        (snap.last_error === null && lastError && lastError.category === 'config_corrupt')
      ) {
        lastError = null;
      }

      if (prevState !== hubState && typeof onStateChange === 'function') {
        try {
          onStateChange(hubState, {
            epoch: snap.epoch,
            seq: snap.seq,
            error: lastError ? Object.assign({}, lastError) : null,
            snapshot: snap,
          });
        } catch (_) {}
      }

      if (typeof onSnapshot === 'function') {
        try {
          onSnapshot(snap);
        } catch (_) {}
      }

      emitUiState();
      return true;
    }

    function applyConnectionState(data) {
      if (!isPlainObject(data)) return false;
      if (!acceptServerVersion(data.epoch, data.seq, { isSnapshot: false })) {
        return false;
      }
      const nextState = typeof data.state === 'string' && data.state ? data.state : hubState;
      hubState = nextState;
      loading = nextState === 'connecting';

      if (hubState === 'connected') {
        lastError = null;
        consecutiveFailures = 0;
        fallbackNotified = false;
      } else if (isPlainObject(data.error)) {
        lastError = Object.assign({}, data.error);
      } else if (
        hubState === 'stopped' ||
        hubState === 'connecting' ||
        (data.error === null && lastError && lastError.category === 'config_corrupt')
      ) {
        lastError = null;
      }

      if (typeof onStateChange === 'function') {
        try {
          onStateChange(hubState, {
            epoch: data.epoch,
            seq: data.seq,
            error: lastError ? Object.assign({}, lastError) : null,
          });
        } catch (_) {}
      }
      emitUiState();
      return true;
    }

    function scheduleReconnect(expectedConnEpoch) {
      if (stopped || expectedConnEpoch !== connectionEpoch) return;
      clearReconnectTimer();
      const exp = Math.min(Math.max(0, consecutiveFailures - 1), 6);
      const delay = Math.min(maxReconnectMs, baseReconnectMs * (2 ** exp));
      reconnectTimer = setTimeout(() => {
        reconnectTimer = null;
        if (stopped || expectedConnEpoch !== connectionEpoch) return;
        openStream();
      }, delay);
    }

    function openStream() {
      if (stopped) return;
      clearReconnectTimer();
      closeEventSource();

      // ST-3: 接続開始前にクライアント世代を採番
      const myConnEpoch = ++connectionEpoch;
      awaitingFreshSnapshot = true;

      if (!allowFileOrigin && typeof location !== 'undefined' && location.protocol === 'file:') {
        sseConnected = false;
        loading = false;
        const errInfo = {
          category: 'file_origin',
          retryable: false,
          message: 'file:// オリジンでは OBS Hub SSE を利用できません。',
        };
        lastError = errInfo;
        emitError(errInfo);
        emitUiState();
        emitFallback({ reason: 'file_origin', recoverable: false, failures: 1, message: errInfo.message });
        return;
      }

      if (!allowNonLocalhost && !isLocalhostEnvironment(apiBase)) {
        sseConnected = false;
        loading = false;
        const errInfo = {
          category: 'non_localhost_unsupported',
          retryable: false,
          message:
            'Phase 1 の OBS Hub SSE は localhost / OBS CEF 環境限定です（LAN / iPad Safari からの SSE は Phase 2a/2c で対応予定）。',
        };
        lastError = errInfo;
        emitError(errInfo);
        emitUiState();
        emitFallback({
          reason: 'non_localhost_unsupported',
          recoverable: false,
          failures: 1,
          message: errInfo.message,
        });
        return;
      }

      const ESCtor = getEventSourceCtor();
      if (!ESCtor) {
        sseConnected = false;
        loading = false;
        const errInfo = {
          category: 'eventsource_unsupported',
          retryable: false,
          message: 'この環境は EventSource (SSE) に対応していません。',
        };
        lastError = errInfo;
        emitError(errInfo);
        emitUiState();
        emitFallback({ reason: 'eventsource_unsupported', recoverable: false, failures: 1 });
        return;
      }

      loading = true;
      emitUiState();

      let es;
      try {
        es = new ESCtor(buildStreamUrl());
      } catch (err) {
        if (stopped || myConnEpoch !== connectionEpoch) return;
        sseConnected = false;
        loading = false;
        consecutiveFailures += 1;
        const errInfo = {
          category: 'sse_error',
          retryable: true,
          message: 'OBS Hub SSE の接続開始に失敗しました。',
        };
        lastError = errInfo;
        emitError(errInfo);
        emitUiState();
        if (consecutiveFailures >= maxFailuresBeforeFallback) {
          emitFallback({ reason: 'sse_unreachable', recoverable: true, failures: consecutiveFailures });
        }
        scheduleReconnect(myConnEpoch);
        return;
      }

      eventSource = es;

      const isCurrent = () => !stopped && myConnEpoch === connectionEpoch && eventSource === es;

      es.onopen = () => {
        if (!isCurrent()) return;
        sseConnected = true;
        consecutiveFailures = 0;
        fallbackNotified = false;
        emitUiState();
      };

      es.addEventListener('snapshot', (ev) => {
        if (!isCurrent()) return;
        const data = safeParseJson(ev && ev.data);
        if (data) applySnapshot(data, { fromFetch: false });
      });

      es.addEventListener('connection_state', (ev) => {
        if (!isCurrent()) return;
        const data = safeParseJson(ev && ev.data);
        if (data) applyConnectionState(data);
      });

      es.addEventListener('scene_changed', (ev) => {
        if (!isCurrent()) return;
        const data = safeParseJson(ev && ev.data);
        if (!data || !acceptServerVersion(data.epoch, data.seq, { isSnapshot: false })) return;
        if (typeof onSceneChanged === 'function') {
          try {
            onSceneChanged(data);
          } catch (_) {}
        }
      });

      es.addEventListener('scene_list_changed', (ev) => {
        if (!isCurrent()) return;
        const data = safeParseJson(ev && ev.data);
        if (!data || !acceptServerVersion(data.epoch, data.seq, { isSnapshot: false })) return;
        if (typeof onSceneListChanged === 'function') {
          try {
            onSceneListChanged(data);
          } catch (_) {}
        }
      });

      es.addEventListener('stream_state_changed', (ev) => {
        if (!isCurrent()) return;
        const data = safeParseJson(ev && ev.data);
        if (!data || !acceptServerVersion(data.epoch, data.seq, { isSnapshot: false })) return;
        if (typeof onStreamStateChanged === 'function') {
          try {
            onStreamStateChanged(data);
          } catch (_) {}
        }
      });

      es.addEventListener('custom_event', (ev) => {
        if (!isCurrent()) return;
        const data = safeParseJson(ev && ev.data);
        if (!data || !acceptServerVersion(data.epoch, data.seq, { isSnapshot: false })) return;
        if (typeof onCustomEvent === 'function') {
          try {
            onCustomEvent(data.event_data, data);
          } catch (_) {}
        }
      });

      es.addEventListener('obs_event', (ev) => {
        if (!isCurrent()) return;
        const data = safeParseJson(ev && ev.data);
        if (!data || !acceptServerVersion(data.epoch, data.seq, { isSnapshot: false })) return;
        if (typeof onObsEvent === 'function') {
          try {
            onObsEvent(data.event_type, data.event_data, data);
          } catch (_) {}
        }
      });

      es.addEventListener('resync_required', (ev) => {
        if (!isCurrent()) return;
        const data = safeParseJson(ev && ev.data);
        if (data && isNonNegativeInt(data.epoch) && data.epoch >= lastServerEpoch) {
          awaitingFreshSnapshot = true;
        }
        fetchState().catch(() => {});
      });

      es.onerror = () => {
        if (!isCurrent()) return;
        closeEventSource();
        sseConnected = false;
        loading = false;
        awaitingFreshSnapshot = true;
        consecutiveFailures += 1;
        const errInfo = {
          category: 'sse_disconnected',
          retryable: true,
          message: 'OBS Hub との SSE 接続が切断されました（再接続中）。',
        };
        lastError = errInfo;
        emitError(errInfo);
        emitUiState();
        if (consecutiveFailures >= maxFailuresBeforeFallback) {
          emitFallback({
            reason: 'sse_unreachable',
            recoverable: true,
            failures: consecutiveFailures,
          });
        }
        scheduleReconnect(myConnEpoch);
      };
    }

    function connect() {
      stopped = false;
      openStream();
    }

    function disconnect() {
      stopped = true;
      connectionEpoch += 1;
      stateFetchEpoch += 1;
      clearReconnectTimer();
      closeEventSource();
      sseConnected = false;
      loading = false;
      awaitingFreshSnapshot = true;
      emitUiState();
    }

    async function fetchState() {
      const doFetch = getFetchFn();
      if (!doFetch) return null;

      // ST-3: await 開始前に世代を採番・記録
      const myFetchEpoch = ++stateFetchEpoch;
      const myConnEpoch = connectionEpoch;
      const wasUninitialized = !initialized;
      if (wasUninitialized) {
        loading = true;
        emitUiState();
      }

      try {
        const res = await doFetch(`${apiBase}/api/obs/hub/state`, { cache: 'no-store' });
        if (myFetchEpoch !== stateFetchEpoch || myConnEpoch !== connectionEpoch) {
          return null;
        }
        if (!res || !res.ok) {
          const status = res ? res.status : 0;
          loading = false;
          const errInfo = {
            category: status === 401 || status === 403 ? 'unauthorized' : 'http_error',
            status,
            retryable: status !== 401 && status !== 403 && status !== 404,
            message: status === 401 || status === 403
              ? 'OBS Hub へのアクセスが認可されていません。'
              : 'OBS Hub 状態の取得に失敗しました。',
          };
          lastError = errInfo;
          emitError(errInfo);
          emitUiState();
          if (status === 401 || status === 403 || status === 404) {
            emitFallback({
              reason: status === 404 ? 'hub_not_found' : 'unauthorized',
              recoverable: false,
              status,
            });
          }
          return null;
        }
        const data = await res.json();
        if (myFetchEpoch !== stateFetchEpoch || myConnEpoch !== connectionEpoch) {
          return null;
        }
        applySnapshot(data, { fromFetch: true });
        return data;
      } catch (_) {
        if (myFetchEpoch !== stateFetchEpoch || myConnEpoch !== connectionEpoch) {
          return null;
        }
        loading = false;
        const errInfo = {
          category: 'network_error',
          retryable: true,
          message: 'OBS Hub 状態の取得中に通信エラーが発生しました。',
        };
        lastError = errInfo;
        emitError(errInfo);
        emitUiState();
        return null;
      }
    }

    function beginOperation() {
      let released = false;
      inFlightCount += 1;
      emitUiState();
      return () => {
        if (released) return;
        released = true;
        inFlightCount = Math.max(0, inFlightCount - 1);
        emitUiState();
      };
    }

    async function runOperation(asyncFn) {
      if (typeof asyncFn !== 'function') return null;
      const done = beginOperation();
      try {
        return await asyncFn();
      } finally {
        done();
      }
    }

    async function requestReconnect() {
      const doFetch = getFetchFn();
      if (!doFetch) return { ok: false, error: { category: 'fetch_unavailable' } };
      // ST-3: await 開始前に世代採番、かつ操作中は inFlightCount を分離管理
      const myConnEpoch = connectionEpoch;
      return await runOperation(async () => {
        const res = await doFetch(`${apiBase}/api/obs/hub/reconnect`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: '{}',
        });
        if (myConnEpoch !== connectionEpoch) {
          return { ok: false, stale: true };
        }
        if (!res || !res.ok) {
          return { ok: false, status: res ? res.status : 0 };
        }
        try {
          return await res.json();
        } catch (_) {
          return { ok: true };
        }
      });
    }

    return {
      connect,
      disconnect,
      fetchState,
      requestReconnect,
      beginOperation,
      runOperation,
      getUiState,
      get snapshot() { return lastSnapshot; },
      get connected() { return Boolean(sseConnected && hubState === 'connected'); },
      get sseConnected() { return Boolean(sseConnected); },
      get state() { return hubState; },
      get serverEpoch() { return lastServerEpoch; },
      get serverSeq() { return lastServerSeq; },
      get inFlightCount() { return inFlightCount; },
    };
  }

  window.OBSWidgetsHubClient = { createObsHubClient };
})();

/**
 * OBS WebSocket Hub フロントエンド共通クライアント (/shared/obs-hub-client.js, Issue #192 Phase 1 / #194 Phase 2a)
 * - GET /api/obs/hub/stream (SSE) 購読・snapshot 初期同期・差分イベント配信
 * - Phase 2a: window.authFetch (X-Widget-Token ヘッダ付与) + ReadableStream + AbortController により
 *   localhost / OBS CEF / LAN / iPad Safari で認証付き SSE 購読に対応（URL クエリへトークンを出さない）
 * - POST /api/obs/hub/command によるホワイトリストコマンド実行 (sendCommand)
 * - 共通モード解決ヘルパー (resolveObsHubEnabled): ?obs_hub=0/1 > OBS_LOCAL_ENV > /api/config > 既定 false (opt-in, Issue #196)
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

  function resolveObsHubEnabled({
    search = (typeof location !== 'undefined' && typeof location.search === 'string') ? location.search : '',
    localEnv: localEnvArg = (typeof window !== 'undefined' && isPlainObject(window.OBS_LOCAL_ENV)) ? window.OBS_LOCAL_ENV : null,
    serverConfig = (typeof window !== 'undefined' && isPlainObject(window.OBS_SERVER_CONFIG)) ? window.OBS_SERVER_CONFIG : null,
    defaultEnabled = false,
  } = {}) {
    if (typeof search === 'string' && search) {
      try {
        const params = new URLSearchParams(search);
        if (params.has('obs_hub')) {
          const raw = String(params.get('obs_hub') || '').trim().toLowerCase();
          if (raw === '1' || raw === 'true') return true;
          if (raw === '0' || raw === 'false') return false;
        }
      } catch (_) {}
    }
    if (isPlainObject(localEnvArg) && typeof localEnvArg.OBS_HUB_ENABLED === 'boolean') {
      return localEnvArg.OBS_HUB_ENABLED;
    }
    if (
      isPlainObject(serverConfig) &&
      Object.prototype.hasOwnProperty.call(serverConfig, 'obs_hub_enabled')
    ) {
      // T3: 明示キーが存在する場合のみ bool 評価（文字列 "true"/"false" 等は安全側 false）
      return serverConfig.obs_hub_enabled === true;
    }
    return defaultEnabled;
  }

  function createSseParser(onEvent) {
    let lineBuffer = '';
    let pendingCR = false;
    let eventName = '';
    let dataLines = [];

    function processLine(line) {
      if (line === '') {
        if (dataLines.length > 0) {
          const ev = eventName || 'message';
          const raw = dataLines.join('\n');
          eventName = '';
          dataLines = [];
          onEvent(ev, raw);
        } else {
          eventName = '';
        }
        return;
      }
      if (line.startsWith(':')) {
        return;
      }
      const colonIdx = line.indexOf(':');
      let field;
      let value;
      if (colonIdx === -1) {
        field = line;
        value = '';
      } else {
        field = line.slice(0, colonIdx);
        value = line.slice(colonIdx + 1);
        if (value.startsWith(' ')) value = value.slice(1);
      }
      if (field === 'event') {
        eventName = value;
      } else if (field === 'data') {
        dataLines.push(value);
      }
    }

    function feed(chunkText) {
      if (typeof chunkText !== 'string' || chunkText.length === 0) return;
      let text = chunkText;
      if (pendingCR) {
        pendingCR = false;
        if (text.startsWith('\n')) text = text.slice(1);
      }
      text = text.replace(/\r\n/g, '\n');
      if (text.endsWith('\r')) {
        pendingCR = true;
        text = text.slice(0, -1) + '\n';
      }
      text = text.replace(/\r/g, '\n');
      lineBuffer += text;

      let nlIdx = lineBuffer.indexOf('\n');
      while (nlIdx !== -1) {
        const line = lineBuffer.slice(0, nlIdx);
        lineBuffer = lineBuffer.slice(nlIdx + 1);
        processLine(line);
        nlIdx = lineBuffer.indexOf('\n');
      }
    }

    return { feed };
  }

  function createObsHubClient({
    apiBase = resolveDefaultApiBase(),
    events = null,
    reconnectBaseMs = 1000,
    reconnectMaxMs = 10000,
    fallbackThreshold = 3,
    allowFileOrigin = false,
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
    let streamAbortController = null;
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

    function canUseFetchStream() {
      return Boolean(
        getFetchFn() &&
        typeof AbortController === 'function' &&
        typeof TextDecoder === 'function' &&
        typeof ReadableStream === 'function'
      );
    }

    function canAttemptFetchStream() {
      return Boolean(
        getFetchFn() &&
        typeof AbortController === 'function' &&
        typeof TextDecoder === 'function'
      );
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

    function abortFetchStream() {
      if (streamAbortController) {
        const ac = streamAbortController;
        streamAbortController = null;
        try {
          ac.abort();
        } catch (_) {}
      }
    }

    function closeActiveStream() {
      closeEventSource();
      abortFetchStream();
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

    function scheduleReconnect(expectedConnEpoch, overrideDelayMs = null) {
      if (stopped || expectedConnEpoch !== connectionEpoch) return;
      clearReconnectTimer();
      const exp = Math.min(Math.max(0, consecutiveFailures - 1), 6);
      const computed = Math.min(maxReconnectMs, baseReconnectMs * (2 ** exp));
      const delay = (typeof overrideDelayMs === 'number' && Number.isFinite(overrideDelayMs) && overrideDelayMs >= 0)
        ? Math.min(maxReconnectMs, Math.max(baseReconnectMs, overrideDelayMs))
        : computed;
      reconnectTimer = setTimeout(() => {
        reconnectTimer = null;
        if (stopped || expectedConnEpoch !== connectionEpoch) return;
        openStream();
      }, delay);
    }

    function handleSseEvent(evName, rawData) {
      if (evName === 'snapshot') {
        const data = safeParseJson(rawData);
        if (data) applySnapshot(data, { fromFetch: false });
      } else if (evName === 'connection_state') {
        const data = safeParseJson(rawData);
        if (data) applyConnectionState(data);
      } else if (evName === 'scene_changed') {
        const data = safeParseJson(rawData);
        if (!data || !acceptServerVersion(data.epoch, data.seq, { isSnapshot: false })) return;
        if (typeof onSceneChanged === 'function') {
          try {
            onSceneChanged(data);
          } catch (_) {}
        }
      } else if (evName === 'scene_list_changed') {
        const data = safeParseJson(rawData);
        if (!data || !acceptServerVersion(data.epoch, data.seq, { isSnapshot: false })) return;
        if (typeof onSceneListChanged === 'function') {
          try {
            onSceneListChanged(data);
          } catch (_) {}
        }
      } else if (evName === 'stream_state_changed') {
        const data = safeParseJson(rawData);
        if (!data || !acceptServerVersion(data.epoch, data.seq, { isSnapshot: false })) return;
        if (typeof onStreamStateChanged === 'function') {
          try {
            onStreamStateChanged(data);
          } catch (_) {}
        }
      } else if (evName === 'custom_event') {
        const data = safeParseJson(rawData);
        if (!data || !acceptServerVersion(data.epoch, data.seq, { isSnapshot: false })) return;
        if (typeof onCustomEvent === 'function') {
          try {
            onCustomEvent(data.event_data, data);
          } catch (_) {}
        }
      } else if (evName === 'obs_event') {
        const data = safeParseJson(rawData);
        if (!data || !acceptServerVersion(data.epoch, data.seq, { isSnapshot: false })) return;
        if (typeof onObsEvent === 'function') {
          try {
            onObsEvent(data.event_type, data.event_data, data);
          } catch (_) {}
        }
      } else if (evName === 'resync_required') {
        const data = safeParseJson(rawData);
        if (data && isNonNegativeInt(data.epoch) && data.epoch >= lastServerEpoch) {
          awaitingFreshSnapshot = true;
        }
        fetchState().catch(() => {});
      }
    }

    function openEventSourceStream(myConnEpoch, ESCtor) {
      let es;
      try {
        es = new ESCtor(buildStreamUrl());
      } catch (_) {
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

      const eventNames = [
        'snapshot',
        'connection_state',
        'scene_changed',
        'scene_list_changed',
        'stream_state_changed',
        'custom_event',
        'obs_event',
        'resync_required',
      ];
      for (const name of eventNames) {
        es.addEventListener(name, (ev) => {
          if (!isCurrent()) return;
          handleSseEvent(name, ev && ev.data);
        });
      }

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

    function openFetchStream(myConnEpoch) {
      const doFetch = getFetchFn();
      if (!doFetch || typeof AbortController !== 'function' || typeof TextDecoder !== 'function') {
        sseConnected = false;
        loading = false;
        const errInfo = {
          category: 'sse_unsupported',
          retryable: false,
          message: 'この環境は認証付き SSE ストリームに対応していません。',
        };
        lastError = errInfo;
        emitError(errInfo);
        emitUiState();
        emitFallback({ reason: 'sse_unsupported', recoverable: false, failures: 1, message: errInfo.message });
        return;
      }

      const ac = new AbortController();
      streamAbortController = ac;
      const isCurrent = () => !stopped && myConnEpoch === connectionEpoch && streamAbortController === ac;

      const handleDisconnect = (overrideDelayMs = null, category = 'sse_disconnected', message = null, status = null) => {
        if (!isCurrent()) return;
        if (streamAbortController === ac) {
          streamAbortController = null;
        }
        sseConnected = false;
        loading = false;
        awaitingFreshSnapshot = true;
        consecutiveFailures += 1;
        const errInfo = {
          category,
          retryable: true,
          message: message || 'OBS Hub との SSE 接続が切断されました（再接続中）。',
        };
        if (status !== null) errInfo.status = status;
        lastError = errInfo;
        emitError(errInfo);
        emitUiState();
        if (consecutiveFailures >= maxFailuresBeforeFallback) {
          emitFallback({
            reason: 'sse_unreachable',
            recoverable: true,
            failures: consecutiveFailures,
            status: status !== null ? status : undefined,
          });
        }
        scheduleReconnect(myConnEpoch, overrideDelayMs);
      };

      (async () => {
        let reader = null;
        try {
          const res = await doFetch(buildStreamUrl(), {
            method: 'GET',
            headers: { Accept: 'text/event-stream' },
            cache: 'no-store',
            signal: ac.signal,
          });
          if (!isCurrent()) {
            try { ac.abort(); } catch (_) {}
            return;
          }
          if (!res || !res.ok) {
            const status = res ? Number(res.status || 0) : 0;
            if (status === 401 || status === 403 || status === 404) {
              if (streamAbortController === ac) streamAbortController = null;
              sseConnected = false;
              loading = false;
              awaitingFreshSnapshot = true;
              const isAuthErr = status === 401 || status === 403;
              const errInfo = {
                category: isAuthErr ? 'unauthorized' : 'hub_not_found',
                retryable: false,
                status,
                message: isAuthErr
                  ? 'OBS Hub SSE へのアクセスが認可されていません（API トークンを確認してください）。'
                  : 'OBS Hub SSE エンドポイントが見つかりません。',
              };
              lastError = errInfo;
              emitError(errInfo);
              emitUiState();
              emitFallback({
                reason: isAuthErr ? 'unauthorized' : 'hub_not_found',
                recoverable: false,
                status,
                failures: 1,
                message: errInfo.message,
              });
              return;
            }
            let retryAfterMs = null;
            if (status === 503 && res && res.headers && typeof res.headers.get === 'function') {
              const rawRa = res.headers.get('Retry-After');
              if (rawRa !== null && rawRa !== undefined && String(rawRa).trim() !== '') {
                const secs = Number(String(rawRa).trim());
                if (Number.isFinite(secs) && secs >= 0) {
                  retryAfterMs = Math.min(maxReconnectMs, Math.max(baseReconnectMs, secs * 1000));
                }
              }
            }
            handleDisconnect(
              retryAfterMs,
              status === 503 ? 'sse_busy' : 'sse_error',
              status === 503
                ? 'OBS Hub SSE の同時接続上限に達しています（再接続待機中）。'
                : 'OBS Hub SSE の接続開始に失敗しました。',
              status || null
            );
            return;
          }

          if (!res.body || typeof res.body.getReader !== 'function') {
            if (streamAbortController === ac) streamAbortController = null;
            sseConnected = false;
            loading = false;
            const errInfo = {
              category: 'stream_unsupported',
              retryable: false,
              message: 'この環境は ReadableStream による SSE 受信に対応していません。',
            };
            lastError = errInfo;
            emitError(errInfo);
            emitUiState();
            emitFallback({
              reason: 'stream_unsupported',
              recoverable: false,
              failures: 1,
              message: errInfo.message,
            });
            return;
          }

          sseConnected = true;
          consecutiveFailures = 0;
          fallbackNotified = false;
          emitUiState();

          reader = res.body.getReader();
          const decoder = new TextDecoder('utf-8');
          const parser = createSseParser((evName, rawData) => {
            if (!isCurrent()) return;
            handleSseEvent(evName, rawData);
          });

          while (isCurrent()) {
            const step = await reader.read();
            if (!isCurrent()) break;
            if (!step || step.done) {
              const tail = decoder.decode();
              if (tail) parser.feed(tail);
              handleDisconnect(null, 'sse_disconnected');
              return;
            }
            if (step.value) {
              const text = decoder.decode(step.value, { stream: true });
              if (text) parser.feed(text);
            }
          }
        } catch (_) {
          if (!isCurrent()) return;
          handleDisconnect(null, 'sse_disconnected');
        } finally {
          if (reader) {
            if (!isCurrent()) {
              try {
                const p = reader.cancel();
                if (p && typeof p.catch === 'function') p.catch(() => {});
              } catch (_) {}
            }
            try {
              reader.releaseLock();
            } catch (_) {}
          }
          if (streamAbortController === ac) {
            streamAbortController = null;
          }
        }
      })();
    }

    function openStream() {
      if (stopped) return;
      clearReconnectTimer();
      closeActiveStream();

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

      // 接続経路の選択:
      // 1. EventSourceImpl が明示注入された場合は既存互換で EventSource を使用
      // 2. authFetch + ReadableStream + AbortController 対応環境では認証付き fetch ストリームを使用 (Phase 2a)
      // 3. localhost で fetch ストリーム非対応環境では従来 EventSource へフォールバック
      if (typeof EventSourceImpl === 'function') {
        loading = true;
        emitUiState();
        openEventSourceStream(myConnEpoch, EventSourceImpl);
        return;
      }

      if (canUseFetchStream()) {
        loading = true;
        emitUiState();
        openFetchStream(myConnEpoch);
        return;
      }

      if (isLocalhostEnvironment(apiBase)) {
        const ESCtor = getEventSourceCtor();
        if (ESCtor) {
          loading = true;
          emitUiState();
          openEventSourceStream(myConnEpoch, ESCtor);
          return;
        }
      }

      if (canAttemptFetchStream()) {
        loading = true;
        emitUiState();
        openFetchStream(myConnEpoch);
        return;
      }

      sseConnected = false;
      loading = false;
      const errInfo = {
        category: 'sse_unsupported',
        retryable: false,
        message: 'この環境は SSE 受信に対応していません。',
      };
      lastError = errInfo;
      emitError(errInfo);
      emitUiState();
      emitFallback({ reason: 'sse_unsupported', recoverable: false, failures: 1, message: errInfo.message });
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
      closeActiveStream();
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

    async function sendCommand(requestType, requestData = {}, { timeoutMs } = {}) {
      const doFetch = getFetchFn();
      if (!doFetch) {
        return {
          ok: false,
          epoch: lastServerEpoch,
          data: null,
          error: {
            category: 'fetch_unavailable',
            retryable: false,
            obs_code: null,
            message: 'この環境ではコマンド送信を実行できません。',
          },
          stale: false,
        };
      }
      // ST-3: await 開始前に世代採番し、runOperation で inFlightCount を独立管理
      const myConnEpoch = connectionEpoch;
      const bodyObj = {
        request_type: requestType,
        request_data: requestData === undefined ? {} : requestData,
      };
      if (timeoutMs !== undefined) {
        bodyObj.timeout_ms = timeoutMs;
      }

      return await runOperation(async () => {
        try {
          const res = await doFetch(`${apiBase}/api/obs/hub/command`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(bodyObj),
          });
          if (myConnEpoch !== connectionEpoch) {
            return { ok: false, stale: true, epoch: lastServerEpoch, data: null, error: null };
          }
          const status = res ? Number(res.status || 0) : 0;
          let parsed = null;
          if (res && typeof res.json === 'function') {
            try {
              parsed = await res.json();
            } catch (_) {
              parsed = null;
            }
          }
          if (myConnEpoch !== connectionEpoch) {
            return { ok: false, stale: true, epoch: lastServerEpoch, data: null, error: null };
          }
          const epochVal = (parsed && isNonNegativeInt(parsed.epoch)) ? parsed.epoch : lastServerEpoch;
          if (res && res.ok && parsed && parsed.ok === true) {
            return {
              ok: true,
              epoch: epochVal,
              data: isPlainObject(parsed.data) ? parsed.data : {},
              error: null,
              status,
              stale: false,
            };
          }
          let errInfo = (parsed && isPlainObject(parsed.error)) ? Object.assign({}, parsed.error) : null;
          if (!errInfo) {
            if (status === 401 || status === 403) {
              errInfo = {
                category: 'unauthorized',
                retryable: false,
                obs_code: null,
                message: 'OBS Hub コマンド実行が認可されていません。',
              };
            } else if (status === 504) {
              errInfo = {
                category: 'timeout',
                retryable: true,
                obs_code: null,
                message: 'OBS との通信がタイムアウトしました。',
              };
            } else {
              errInfo = {
                category: status === 503 ? 'hub_disconnected' : 'http_error',
                retryable: status >= 500 || status === 0,
                obs_code: null,
                message: 'OBS Hub コマンドの実行に失敗しました。',
              };
            }
          }
          return {
            ok: false,
            epoch: epochVal,
            data: null,
            error: errInfo,
            status,
            stale: false,
          };
        } catch (_) {
          if (myConnEpoch !== connectionEpoch) {
            return { ok: false, stale: true, epoch: lastServerEpoch, data: null, error: null };
          }
          return {
            ok: false,
            epoch: lastServerEpoch,
            data: null,
            error: {
              category: 'network_error',
              retryable: true,
              obs_code: null,
              message: 'OBS Hub コマンド送信中に通信エラーが発生しました。',
            },
            stale: false,
          };
        }
      });
    }

    return {
      connect,
      disconnect,
      fetchState,
      sendCommand,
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

  window.OBSWidgetsHubClient = {
    createObsHubClient,
    resolveObsHubEnabled,
  };
})();

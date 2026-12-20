/**
 * ChatCanvas/js/overlay.js
 * OBS ブラウザソース用 統合オーバーレイ（2 層構成・障害分離）。
 *
 * レイヤー 1 (z-index: 1): サーバー側の /api/chatcanvas/stream (SSE) と /api/chatcanvas/state に従う共有画像。
 *   - OBS WebSocket や外部 CDN には一切依存しない。
 *   - 未共有時・エラー時・切断時（再同期失敗時）は常に空白（完全透過）へ倒す (Fail-Closed)。
 *   - 単調増加する世代カウンタ (stateEpoch) と (seq, updated_at) 複合キーにより、
 *     古い同期結果・古い画像読み込み完了・再起動後の同一 seq 衝突による上書きを防ぐ。
 *
 * レイヤー 2 (z-index: 2): OBS WebSocket (BroadcastCustomEvent) による 1920x1080 注記キャンバス。
 *   - CDN (obs-websocket-js) 遮断・OBS 未接続・認証失敗時は無害に無効化し、
 *     レイヤー 1 の SSE 共有画像および Fail-Closed 動作へ一切影響を与えない。
 */
(() => {
  'use strict';

  /* ========================================================
   * Layer 1: SSE 共有画像（Fail-Closed）
   * ======================================================== */
  const imgEl = document.getElementById('shared-image');
  const RECONNECT_DELAY_MS = 2500;

  let eventSource = null;
  let reconnectTimer = null;
  let currentObjectUrl = null;
  let stateEpoch = 0;
  let appliedImageKey = null;
  let latestDesiredKey = null;
  let desiredActive = false;

  function makeImageKey(seq, updatedAt) {
    const normalizedUpdatedAt = (typeof updatedAt === 'number' && Number.isFinite(updatedAt))
      ? String(updatedAt)
      : String(updatedAt || '');
    return `${seq}:${normalizedUpdatedAt}`;
  }

  function revokeCurrentUrl() {
    if (currentObjectUrl) {
      try {
        URL.revokeObjectURL(currentObjectUrl);
      } catch (_) {}
      currentObjectUrl = null;
    }
  }

  function clearAnnotationCanvas() {
    try {
      const canvas = document.getElementById('annotate-canvas');
      if (!canvas) return;
      const ctx = canvas.getContext('2d');
      if (!ctx) return;
      ctx.clearRect(0, 0, canvas.width, canvas.height);
    } catch (_) {}
  }

  function shouldClearAnnotationsOnTransition(prevActive, prevKey, nextActive, nextKey) {
    const Annotate = window.ChatCanvasAnnotate;
    if (Annotate && typeof Annotate.shouldClearOverlayAnnotations === 'function') {
      return Annotate.shouldClearOverlayAnnotations(prevActive, prevKey, nextActive, nextKey);
    }
    if (prevActive !== true) return false;
    if (nextActive !== true) return true;
    return prevKey !== null && prevKey !== '' && prevKey !== nextKey;
  }

  function clearDisplay() {
    const wasActive = desiredActive;
    const prevKey = latestDesiredKey;
    desiredActive = false;
    appliedImageKey = null;
    latestDesiredKey = null;
    if (imgEl) {
      imgEl.hidden = true;
      imgEl.removeAttribute('src');
    }
    revokeCurrentUrl();
    if (shouldClearAnnotationsOnTransition(wasActive, prevKey, false, null)) {
      clearAnnotationCanvas();
    }
  }

  function decodeImageUrl(url) {
    return new Promise((resolve, reject) => {
      const probe = new Image();
      probe.onload = () => resolve();
      probe.onerror = () => reject(new Error('Image decode failed'));
      probe.src = url;
    });
  }

  async function loadImageForState(seq, updatedAt, imageKey, epoch) {
    const qs = `seq=${encodeURIComponent(String(seq))}&t=${encodeURIComponent(String(updatedAt || ''))}`;
    const url = `/api/chatcanvas/image?${qs}`;
    let blobUrl = null;
    try {
      const res = await fetch(url, { cache: 'no-store' });
      if (epoch !== stateEpoch || !desiredActive || latestDesiredKey !== imageKey) {
        return;
      }
      if (!res.ok) {
        clearDisplay();
        return;
      }
      const blob = await res.blob();
      if (epoch !== stateEpoch || !desiredActive || latestDesiredKey !== imageKey) {
        return;
      }
      blobUrl = URL.createObjectURL(blob);
      await decodeImageUrl(blobUrl);
      if (epoch !== stateEpoch || !desiredActive || latestDesiredKey !== imageKey) {
        try { URL.revokeObjectURL(blobUrl); } catch (_) {}
        return;
      }
      const prevUrl = currentObjectUrl;
      currentObjectUrl = blobUrl;
      blobUrl = null;
      if (imgEl) {
        imgEl.src = currentObjectUrl;
        imgEl.hidden = false;
      }
      appliedImageKey = imageKey;
      if (prevUrl) {
        try { URL.revokeObjectURL(prevUrl); } catch (_) {}
      }
    } catch (_) {
      if (blobUrl) {
        try { URL.revokeObjectURL(blobUrl); } catch (_) {}
      }
      if (epoch === stateEpoch && latestDesiredKey === imageKey) {
        clearDisplay();
      }
    }
  }

  function applyState(state, epoch) {
    if (epoch !== stateEpoch) {
      return;
    }
    if (!state || typeof state !== 'object') {
      clearDisplay();
      return;
    }
    const seq = Number(state.seq);
    if (!Number.isFinite(seq)) {
      clearDisplay();
      return;
    }
    if (state.active !== true) {
      clearDisplay();
      return;
    }
    const imageKey = makeImageKey(seq, state.updated_at);
    const shouldClearAnnotations = shouldClearAnnotationsOnTransition(
      desiredActive,
      latestDesiredKey,
      true,
      imageKey
    );
    desiredActive = true;
    latestDesiredKey = imageKey;
    if (shouldClearAnnotations) {
      clearAnnotationCanvas();
    }
    if (appliedImageKey === imageKey && imgEl && !imgEl.hidden) {
      return;
    }
    loadImageForState(seq, state.updated_at, imageKey, epoch);
  }

  async function syncStateOnce() {
    const myEpoch = ++stateEpoch;
    try {
      const res = await fetch('/api/chatcanvas/state', { cache: 'no-store' });
      if (myEpoch !== stateEpoch) {
        return;
      }
      if (!res.ok) {
        clearDisplay();
        return;
      }
      const data = await res.json();
      if (myEpoch !== stateEpoch) {
        return;
      }
      applyState(data, myEpoch);
    } catch (_) {
      if (myEpoch !== stateEpoch) {
        return;
      }
      clearDisplay();
    }
  }

  function scheduleReconnect() {
    if (reconnectTimer !== null) return;
    reconnectTimer = setTimeout(() => {
      reconnectTimer = null;
      connectStream();
    }, RECONNECT_DELAY_MS);
  }

  function closeStream() {
    if (eventSource) {
      try {
        eventSource.close();
      } catch (_) {}
      eventSource = null;
    }
  }

  function connectStream() {
    closeStream();
    try {
      const es = new EventSource('/api/chatcanvas/stream');
      eventSource = es;

      es.onopen = () => {
        // 再接続直後にサーバー最新状態と確実に同期する
        syncStateOnce();
      };

      es.onmessage = (event) => {
        const myEpoch = ++stateEpoch;
        try {
          const data = JSON.parse(event.data);
          applyState(data, myEpoch);
        } catch (_) {
          if (myEpoch === stateEpoch) {
            clearDisplay();
          }
        }
      };

      es.onerror = () => {
        closeStream();
        // 切断時は最新 state を再確認し、取得失敗または未共有なら空白へ倒す
        syncStateOnce();
        scheduleReconnect();
      };
    } catch (_) {
      stateEpoch += 1;
      clearDisplay();
      scheduleReconnect();
    }
  }

  /* ========================================================
   * Layer 2: OBS WebSocket 注記レイヤー（完全障害分離・Phase 2a Hub 既定 ON）
   * ======================================================== */
  let obsClient = null;
  let directClientStarted = false;
  let hubClientStarted = false;
  let obsTransportInitEpoch = 0;

  function initAnnotationLayer() {
    try {
      const annotateCanvas = document.getElementById('annotate-canvas');
      const Annotate = window.ChatCanvasAnnotate;
      if (!annotateCanvas || !Annotate) return;
      const annotateCtx = annotateCanvas.getContext('2d');
      if (!annotateCtx) return;

      const handleCustomEvent = (raw) => {
        try {
          Annotate.applyCustomEventToCanvas(
            annotateCtx,
            annotateCanvas.width,
            annotateCanvas.height,
            raw
          );
        } catch (_) {}
      };

      const startDirectObsClient = () => {
        if (directClientStarted) return;
        // CDN 遮断等で OBSWebSocket または OBSWidgetsClient が利用不可なら無害に無効化
        if (typeof window.OBSWebSocket !== 'function') return;
        if (!window.OBSWidgetsClient || typeof window.OBSWidgetsClient.createManagedObsClient !== 'function') return;
        directClientStarted = true;
        obsClient = window.OBSWidgetsClient.createManagedObsClient({
          reconnectDelayMs: 3000,
          setupListeners: (obs) => {
            obs.on('CustomEvent', handleCustomEvent);
          }
        });
        if (obsClient && typeof obsClient.connect === 'function') {
          obsClient.connect();
        }
      };

      const startHubObsClient = () => {
        if (hubClientStarted) return;
        const hubApi = window.OBSWidgetsHubClient;
        if (!hubApi || typeof hubApi.createObsHubClient !== 'function') {
          startDirectObsClient();
          return;
        }
        hubClientStarted = true;
        const hubClient = hubApi.createObsHubClient({
          events: ['custom_event'],
          onCustomEvent: (eventData) => {
            handleCustomEvent(eventData);
          },
          onFallback: (info) => {
            const reason = (info && info.reason) || 'unknown';
            const detail = info && info.message ? `: ${info.message}` : '';
            try {
              console.warn(`[ChatCanvas] OBS Hub fallback (${reason})${detail}`);
            } catch (_) {}
            if (info && info.recoverable === false) {
              hubClient.disconnect();
              if (obsClient === hubClient) obsClient = null;
              startDirectObsClient();
            }
          }
        });
        obsClient = hubClient;
        hubClient.connect();
      };

      const hubApi = window.OBSWidgetsHubClient;
      const hasHubClient = Boolean(
        hubApi &&
        typeof hubApi.createObsHubClient === 'function' &&
        typeof hubApi.resolveObsHubEnabled === 'function'
      );
      const explicitHubOptIn = hasHubClient ? hubApi.resolveObsHubEnabled({ defaultEnabled: null }) : false;
      const env = window.OBSWidgetsEnv || {};

      if (!hasHubClient || explicitHubOptIn === false) {
        startDirectObsClient();
      } else if (explicitHubOptIn === true) {
        startHubObsClient();
      } else if (env.configReady && typeof env.configReady.then === 'function') {
        const initEpoch = ++obsTransportInitEpoch;
        env.configReady
          .then((sData) => {
            if (initEpoch !== obsTransportInitEpoch) return;
            if (hubApi.resolveObsHubEnabled({ serverConfig: sData, defaultEnabled: false })) {
              startHubObsClient();
            } else {
              startDirectObsClient();
            }
          })
          .catch(() => {
            if (initEpoch !== obsTransportInitEpoch) return;
            startDirectObsClient();
          });
      } else {
        startDirectObsClient();
      }
    } catch (_) {
      // 注記レイヤー初期化失敗時は共有画像レイヤーへ影響させず黙って無効化する
      obsClient = null;
    }
  }

  window.addEventListener('beforeunload', () => {
    obsTransportInitEpoch += 1;
    closeStream();
    revokeCurrentUrl();
    if (obsClient && typeof obsClient.disconnect === 'function') {
      try {
        obsClient.disconnect();
      } catch (_) {}
    }
  });

  // 初期状態は必ず空白から開始し、共有画像 (SSE) と注記 (OBS WS) を独立起動する
  clearDisplay();
  syncStateOnce();
  connectStream();
  initAnnotationLayer();
})();

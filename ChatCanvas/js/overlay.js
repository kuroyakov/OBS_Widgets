/**
 * ChatCanvas/js/overlay.js
 * OBS ブラウザソース用オーバーレイ。
 * - サーバー側の /api/chatcanvas/stream (SSE) と /api/chatcanvas/state にのみ従う。
 * - OBS WebSocket には依存しない。
 * - 未共有時・エラー時・切断時（再同期失敗時）は常に空白（完全透過）へ倒す (Fail-Closed)。
 * - 単調増加する世代カウンタ (stateEpoch) と (seq, updated_at) 複合キーにより、
 *   古い同期結果・古い画像読み込み完了・再起動後の同一 seq 衝突による上書きを防ぐ。
 */
(() => {
  'use strict';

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

  function clearDisplay() {
    desiredActive = false;
    appliedImageKey = null;
    latestDesiredKey = null;
    if (imgEl) {
      imgEl.hidden = true;
      imgEl.removeAttribute('src');
    }
    revokeCurrentUrl();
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
    desiredActive = true;
    latestDesiredKey = imageKey;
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

  window.addEventListener('beforeunload', () => {
    closeStream();
    revokeCurrentUrl();
  });

  // 初期状態は必ず空白から開始し、サーバーへ同期する
  clearDisplay();
  syncStateOnce();
  connectStream();
})();

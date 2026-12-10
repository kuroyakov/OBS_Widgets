/**
 * ChatCanvas/js/overlay.js
 * OBS ブラウザソース用オーバーレイ。
 * - サーバー側の /api/chatcanvas/stream (SSE) と /api/chatcanvas/state にのみ従う。
 * - OBS WebSocket には依存しない。
 * - 未共有時・エラー時・切断時（再同期失敗時）は常に空白（完全透過）へ倒す (Fail-Closed)。
 * - 非同期画像取得には seq 世代一致チェックを行い、古い画像完了による上書きを防ぐ。
 */
(() => {
  'use strict';

  const imgEl = document.getElementById('shared-image');
  const RECONNECT_DELAY_MS = 2500;

  let eventSource = null;
  let reconnectTimer = null;
  let currentObjectUrl = null;
  let appliedSeq = null;
  let latestDesiredSeq = null;
  let desiredActive = false;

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
    appliedSeq = null;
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

  async function loadImageForSeq(seq) {
    const url = `/api/chatcanvas/image?seq=${encodeURIComponent(String(seq))}`;
    let blobUrl = null;
    try {
      const res = await fetch(url, { cache: 'no-store' });
      if (!desiredActive || latestDesiredSeq !== seq) {
        return;
      }
      if (!res.ok) {
        clearDisplay();
        return;
      }
      const blob = await res.blob();
      if (!desiredActive || latestDesiredSeq !== seq) {
        return;
      }
      blobUrl = URL.createObjectURL(blob);
      await decodeImageUrl(blobUrl);
      if (!desiredActive || latestDesiredSeq !== seq) {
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
      appliedSeq = seq;
      if (prevUrl) {
        try { URL.revokeObjectURL(prevUrl); } catch (_) {}
      }
    } catch (_) {
      if (blobUrl) {
        try { URL.revokeObjectURL(blobUrl); } catch (_) {}
      }
      if (latestDesiredSeq === seq) {
        clearDisplay();
      }
    }
  }

  function applyState(state) {
    if (!state || typeof state !== 'object') {
      latestDesiredSeq = null;
      clearDisplay();
      return;
    }
    const seq = Number(state.seq);
    if (!Number.isFinite(seq)) {
      latestDesiredSeq = null;
      clearDisplay();
      return;
    }
    if (state.active !== true) {
      latestDesiredSeq = seq;
      clearDisplay();
      return;
    }
    desiredActive = true;
    latestDesiredSeq = seq;
    if (appliedSeq === seq && imgEl && !imgEl.hidden) {
      return;
    }
    loadImageForSeq(seq);
  }

  async function syncStateOnce() {
    try {
      const res = await fetch('/api/chatcanvas/state', { cache: 'no-store' });
      if (!res.ok) {
        latestDesiredSeq = null;
        clearDisplay();
        return;
      }
      const data = await res.json();
      applyState(data);
    } catch (_) {
      latestDesiredSeq = null;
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
        try {
          const data = JSON.parse(event.data);
          applyState(data);
        } catch (_) {
          latestDesiredSeq = null;
          clearDisplay();
        }
      };

      es.onerror = () => {
        closeStream();
        // 切断時は最新 state を再確認し、取得失敗または未共有なら空白へ倒す
        syncStateOnce();
        scheduleReconnect();
      };
    } catch (_) {
      latestDesiredSeq = null;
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

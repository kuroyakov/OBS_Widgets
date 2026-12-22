'use strict';

/**
 * KeyboardVisualizer BGM フェード用ステップタイマー Web Worker (Issue #218)
 * - 非アクティブタブでのメインスレッド setTimeout 間引きを回避するため、
 *   Worker スレッド側でステップ待機を行い、完了時に token 付き tick を返す。
 */
let activeTimerId = null;
let activeToken = null;

self.onmessage = function onMessage(ev) {
  const msg = ev && ev.data;
  if (!msg || typeof msg !== 'object') return;

  if (msg.type === 'cancel') {
    if (activeTimerId !== null) {
      clearTimeout(activeTimerId);
      activeTimerId = null;
    }
    activeToken = null;
    return;
  }

  if (msg.type === 'sleep') {
    if (activeTimerId !== null) {
      clearTimeout(activeTimerId);
      activeTimerId = null;
    }
    const token = msg.token;
    const ms = (typeof msg.ms === 'number' && Number.isFinite(msg.ms) && msg.ms >= 0) ? msg.ms : 0;
    activeToken = token;
    activeTimerId = setTimeout(() => {
      activeTimerId = null;
      if (activeToken !== token) return;
      activeToken = null;
      self.postMessage({ type: 'tick', token });
    }, ms);
  }
};

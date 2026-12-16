/**
 * ChatCanvas/js/annotate.js
 * 統合版 ChatCanvas / WebCanvas 向けの純粋注記モジュール（UMD: ブラウザ / Node.js 両対応）。
 *
 * 責務:
 * - 注記描画プリミティブ（ペン・矢印・矩形・楕円）および履歴再描画
 * - BroadcastCustomEvent ペイロードの厳格なホワイトリスト生成・検証（画像・ソース名・OCR 等の混入を構造的に遮断）
 * - 共有モードとは完全分離された注記 Undo/Redo 履歴管理
 * - 16:9 ステージ座標変換・レイアウト算出（非 16:9 や 0px での NaN / ゼロ除算防止）
 * - 自動更新ポーリング発火条件の純粋判定
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) {
    module.exports = factory();
  } else {
    root.ChatCanvasAnnotate = factory();
  }
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  const STAGE_WIDTH = 1920;
  const STAGE_HEIGHT = 1080;

  const PAD_MODES = Object.freeze({
    SHARE: 'share',
    ANNOTATE: 'annotate'
  });

  const TOOLS = Object.freeze({
    PEN: 'pen',
    ARROW: 'arrow',
    RECT: 'rect',
    ELLIPSE: 'ellipse'
  });

  const ALLOWED_TOOLS = Object.freeze([
    TOOLS.PEN,
    TOOLS.ARROW,
    TOOLS.RECT,
    TOOLS.ELLIPSE
  ]);

  const ALLOWED_COLORS = Object.freeze([
    '#ef4444',
    '#facc15',
    '#06b6d4',
    '#ffffff'
  ]);

  const ALLOWED_WIDTHS = Object.freeze([4, 8, 14]);

  const DEFAULT_COLOR = '#ef4444';
  const DEFAULT_WIDTH = 8;
  const MIN_WIDTH = 1;
  const MAX_WIDTH = 64;
  const HEX_COLOR_RE = /^#[0-9a-fA-F]{6}$/;

  function parseInitialPadMode(search) {
    if (typeof search !== 'string' || !search) {
      return PAD_MODES.SHARE;
    }
    try {
      const qs = search.startsWith('?') ? search.slice(1) : search;
      const params = new URLSearchParams(qs);
      const raw = (params.get('mode') || '').trim().toLowerCase();
      if (raw === PAD_MODES.ANNOTATE) {
        return PAD_MODES.ANNOTATE;
      }
    } catch (_) {}
    return PAD_MODES.SHARE;
  }

  function clampNorm(value) {
    if (typeof value !== 'number' || !Number.isFinite(value)) {
      return null;
    }
    if (value < 0) return 0;
    if (value > 1) return 1;
    return value;
  }

  function sanitizeColor(color) {
    if (typeof color === 'string') {
      const trimmed = color.trim();
      if (HEX_COLOR_RE.test(trimmed)) {
        return trimmed.toLowerCase();
      }
    }
    return DEFAULT_COLOR;
  }

  function sanitizeWidth(width) {
    const num = Number(width);
    if (!Number.isFinite(num) || num <= 0) {
      return DEFAULT_WIDTH;
    }
    if (num < MIN_WIDTH) return MIN_WIDTH;
    if (num > MAX_WIDTH) return MAX_WIDTH;
    return num;
  }

  function sanitizePoint(pt) {
    if (!pt || typeof pt !== 'object') return null;
    const normX = clampNorm(pt.normX);
    const normY = clampNorm(pt.normY);
    if (normX === null || normY === null) return null;
    return { normX, normY };
  }

  /**
   * 履歴アイテムを許可フィールドのみへ正規化する。
   * imageData / sourceName / ocrText / pxX / pxY 等の余剰フィールドは一切残さない。
   */
  function sanitizeStrokeItem(item) {
    if (!item || typeof item !== 'object') return null;
    const type = item.type;
    const color = sanitizeColor(item.color);
    const width = sanitizeWidth(item.width);

    if (type === TOOLS.PEN) {
      if (!Array.isArray(item.points)) return null;
      const points = [];
      for (let i = 0; i < item.points.length; i++) {
        const pt = sanitizePoint(item.points[i]);
        if (pt) points.push(pt);
      }
      if (points.length < 2) return null;
      return {
        type: TOOLS.PEN,
        color,
        width,
        points
      };
    }

    if (type === TOOLS.ARROW || type === TOOLS.RECT || type === TOOLS.ELLIPSE) {
      const x1 = clampNorm(item.x1);
      const y1 = clampNorm(item.y1);
      const x2 = clampNorm(item.x2);
      const y2 = clampNorm(item.y2);
      if (x1 === null || y1 === null || x2 === null || y2 === null) {
        return null;
      }
      return {
        type,
        color,
        width,
        x1,
        y1,
        x2,
        y2
      };
    }

    return null;
  }

  function buildDrawLinePayload(x1, y1, x2, y2, color, width) {
    const nx1 = clampNorm(x1);
    const ny1 = clampNorm(y1);
    const nx2 = clampNorm(x2);
    const ny2 = clampNorm(y2);
    if (nx1 === null || ny1 === null || nx2 === null || ny2 === null) {
      return null;
    }
    return {
      type: 'draw_line',
      x1: nx1,
      y1: ny1,
      x2: nx2,
      y2: ny2,
      color: sanitizeColor(color),
      width: sanitizeWidth(width)
    };
  }

  function buildSyncHistoryPayload(history) {
    const sanitized = [];
    if (Array.isArray(history)) {
      for (let i = 0; i < history.length; i++) {
        const item = sanitizeStrokeItem(history[i]);
        if (item) sanitized.push(item);
      }
    }
    return {
      type: 'sync_history',
      history: sanitized
    };
  }

  function buildClearPayload() {
    return { type: 'clear' };
  }

  function validateCustomEventPayload(raw) {
    if (!raw || typeof raw !== 'object') return null;
    const data = (raw.eventData && typeof raw.eventData === 'object') ? raw.eventData : raw;
    if (!data || typeof data !== 'object') return null;

    if (data.type === 'draw_line') {
      return buildDrawLinePayload(data.x1, data.y1, data.x2, data.y2, data.color, data.width);
    }
    if (data.type === 'sync_history') {
      return buildSyncHistoryPayload(data.history);
    }
    if (data.type === 'clear') {
      return buildClearPayload();
    }
    return null;
  }

  /**
   * 16:9 ステージの表示寸法を算出する。0px や非有限値でも安全に正の整数を返す。
   */
  function computeStageLayout(containerWidth, containerHeight, aspectWidth, aspectHeight) {
    const cw = Number(containerWidth);
    const ch = Number(containerHeight);
    const aw = Number(aspectWidth) > 0 ? Number(aspectWidth) : 16;
    const ah = Number(aspectHeight) > 0 ? Number(aspectHeight) : 9;

    if (!Number.isFinite(cw) || !Number.isFinite(ch) || cw <= 0 || ch <= 0) {
      return { width: 1, height: 1 };
    }

    let w = cw;
    let h = cw * (ah / aw);
    if (h > ch) {
      h = ch;
      w = ch * (aw / ah);
    }

    return {
      width: Math.max(1, Math.floor(w)),
      height: Math.max(1, Math.floor(h))
    };
  }

  /**
   * クライアント座標を正規化座標 [0, 1] およびステージピクセル座標へ変換する。
   * 0px 矩形や非有限入力では NaN を出さず null を返す。
   */
  function clientToNormalizedStage(clientX, clientY, rect, stageWidth, stageHeight) {
    if (!rect || typeof rect !== 'object') return null;
    if (
      typeof clientX !== 'number' || !Number.isFinite(clientX) ||
      typeof clientY !== 'number' || !Number.isFinite(clientY) ||
      typeof rect.left !== 'number' || !Number.isFinite(rect.left) ||
      typeof rect.top !== 'number' || !Number.isFinite(rect.top) ||
      typeof rect.width !== 'number' || !Number.isFinite(rect.width) || rect.width <= 0 ||
      typeof rect.height !== 'number' || !Number.isFinite(rect.height) || rect.height <= 0
    ) {
      return null;
    }

    const sw = (typeof stageWidth === 'number' && Number.isFinite(stageWidth) && stageWidth > 0)
      ? stageWidth
      : STAGE_WIDTH;
    const sh = (typeof stageHeight === 'number' && Number.isFinite(stageHeight) && stageHeight > 0)
      ? stageHeight
      : STAGE_HEIGHT;

    const normX = clampNorm((clientX - rect.left) / rect.width);
    const normY = clampNorm((clientY - rect.top) / rect.height);
    if (normX === null || normY === null) return null;

    return {
      normX,
      normY,
      pxX: normX * sw,
      pxY: normY * sh
    };
  }

  /**
   * 注記モードの自動プレビュー更新を実行すべきか判定する。
   * 共有モード中・共有中・履歴あり・描画中・非表示タブでは必ず false。
   */
  function shouldRunAnnotateAutoSync(state) {
    if (!state || typeof state !== 'object') return false;
    if (state.padMode !== PAD_MODES.ANNOTATE) return false;
    if (state.liveActive === true) return false;
    if (state.isAutoSyncEnabled !== true) return false;
    if (state.documentHidden === true) return false;
    if (state.isDrawing === true) return false;
    if (Number(state.historyCount) > 0) return false;
    if (state.isConnected !== true) return false;
    if (state.hasSource !== true) return false;
    if (state.isFetchingScreenshot === true) return false;
    return true;
  }

  /**
   * 共有状態 (SSE) の遷移に伴い、オーバーレイの注記キャンバスをクリアすべきか判定する。
   * - active: true -> false（共有解除 / Fail-Closed）で true
   * - active: true のまま (seq, updated_at) キーが変化（別画像への再共有）で true
   * - active: false 継続中（未共有時の SSE 切断・再接続を含む）は false（障害分離・未共有注記を維持）
   */
  function shouldClearOverlayAnnotations(prevActive, prevImageKey, nextActive, nextImageKey) {
    if (prevActive !== true) return false;
    if (nextActive !== true) return true;
    return prevImageKey !== null && prevImageKey !== '' && prevImageKey !== nextImageKey;
  }

  function cloneStrokeItem(item) {
    if (item.type === TOOLS.PEN) {
      return {
        type: TOOLS.PEN,
        color: item.color,
        width: item.width,
        points: item.points.map((pt) => ({ normX: pt.normX, normY: pt.normY }))
      };
    }
    return {
      type: item.type,
      color: item.color,
      width: item.width,
      x1: item.x1,
      y1: item.y1,
      x2: item.x2,
      y2: item.y2
    };
  }

  function createAnnotateHistory() {
    let items = [];
    let redoStack = [];

    return {
      push(rawItem) {
        const sanitized = sanitizeStrokeItem(rawItem);
        if (!sanitized) return false;
        items.push(sanitized);
        redoStack = [];
        return true;
      },
      undo() {
        if (items.length === 0) return false;
        const popped = items.pop();
        redoStack.push(popped);
        return true;
      },
      redo() {
        if (redoStack.length === 0) return false;
        const restored = redoStack.pop();
        items.push(restored);
        return true;
      },
      clear() {
        const hadAny = items.length > 0 || redoStack.length > 0;
        items = [];
        redoStack = [];
        return hadAny;
      },
      canUndo() {
        return items.length > 0;
      },
      canRedo() {
        return redoStack.length > 0;
      },
      count() {
        return items.length;
      },
      getItems() {
        return items.map(cloneStrokeItem);
      }
    };
  }

  /* ========================================================
   * 図形・ストローク描画プリミティブ（WebCanvas/js/shapes.js 同等）
   * ======================================================== */
  function drawPenSegment(context, x1, y1, x2, y2, color, width) {
    if (!context) return;
    context.save();
    context.beginPath();
    context.lineCap = 'round';
    context.lineJoin = 'round';
    context.strokeStyle = sanitizeColor(color);
    context.lineWidth = sanitizeWidth(width);
    context.moveTo(x1, y1);
    context.lineTo(x2, y2);
    context.stroke();
    context.restore();
  }

  function drawArrow(context, x1, y1, x2, y2, color, width) {
    if (!context) return;
    const dx = x2 - x1;
    const dy = y2 - y1;
    const dist = Math.sqrt(dx * dx + dy * dy);
    if (!Number.isFinite(dist) || dist < 4) return;

    const safeColor = sanitizeColor(color);
    const safeWidth = sanitizeWidth(width);
    const angle = Math.atan2(dy, dx);
    const cosA = Math.cos(angle);
    const sinA = Math.sin(angle);

    const headLength = Math.max(20, safeWidth * 2.8);
    const headWidth = Math.max(16, safeWidth * 2.4);

    const shaftEndX = x2 - (headLength - 3) * cosA;
    const shaftEndY = y2 - (headLength - 3) * sinA;

    context.save();
    context.beginPath();
    context.strokeStyle = safeColor;
    context.lineWidth = safeWidth;
    context.lineCap = 'round';
    context.moveTo(x1, y1);
    context.lineTo(shaftEndX, shaftEndY);
    context.stroke();
    context.restore();

    const baseX = x2 - headLength * cosA;
    const baseY = y2 - headLength * sinA;
    const perpX = -sinA * (headWidth / 2);
    const perpY = cosA * (headWidth / 2);

    context.save();
    context.beginPath();
    context.fillStyle = safeColor;
    context.strokeStyle = safeColor;
    context.lineWidth = 1;
    context.lineJoin = 'round';

    context.moveTo(x2, y2);
    context.lineTo(baseX + perpX, baseY + perpY);
    context.lineTo(baseX - perpX, baseY - perpY);
    context.closePath();
    context.fill();
    context.stroke();
    context.restore();
  }

  function drawRect(context, x1, y1, x2, y2, color, width) {
    if (!context) return;
    context.save();
    context.beginPath();
    context.strokeStyle = sanitizeColor(color);
    context.lineWidth = sanitizeWidth(width);
    context.lineCap = 'round';
    context.lineJoin = 'round';
    const minX = Math.min(x1, x2);
    const minY = Math.min(y1, y2);
    const w = Math.abs(x2 - x1);
    const h = Math.abs(y2 - y1);
    context.strokeRect(minX, minY, w, h);
    context.restore();
  }

  function drawEllipse(context, x1, y1, x2, y2, color, width) {
    if (!context) return;
    const rx = Math.abs(x2 - x1) / 2;
    const ry = Math.abs(y2 - y1) / 2;
    if (!Number.isFinite(rx) || !Number.isFinite(ry) || rx === 0 || ry === 0) return;
    const cx = Math.min(x1, x2) + rx;
    const cy = Math.min(y1, y2) + ry;

    context.save();
    context.beginPath();
    context.strokeStyle = sanitizeColor(color);
    context.lineWidth = sanitizeWidth(width);
    context.ellipse(cx, cy, rx, ry, 0, 0, Math.PI * 2);
    context.stroke();
    context.restore();
  }

  function renderAnnotateHistory(context, width, height, history) {
    if (!context) return;
    const w = Number(width);
    const h = Number(height);
    if (!Number.isFinite(w) || !Number.isFinite(h) || w <= 0 || h <= 0) return;

    context.clearRect(0, 0, w, h);
    if (!Array.isArray(history)) return;

    for (let i = 0; i < history.length; i++) {
      const item = sanitizeStrokeItem(history[i]);
      if (!item) continue;

      if (item.type === TOOLS.PEN) {
        context.save();
        context.beginPath();
        context.lineCap = 'round';
        context.lineJoin = 'round';
        context.strokeStyle = item.color;
        context.lineWidth = item.width;
        context.moveTo(item.points[0].normX * w, item.points[0].normY * h);
        for (let j = 1; j < item.points.length; j++) {
          context.lineTo(item.points[j].normX * w, item.points[j].normY * h);
        }
        context.stroke();
        context.restore();
      } else if (item.type === TOOLS.ARROW) {
        drawArrow(context, item.x1 * w, item.y1 * h, item.x2 * w, item.y2 * h, item.color, item.width);
      } else if (item.type === TOOLS.RECT) {
        drawRect(context, item.x1 * w, item.y1 * h, item.x2 * w, item.y2 * h, item.color, item.width);
      } else if (item.type === TOOLS.ELLIPSE) {
        drawEllipse(context, item.x1 * w, item.y1 * h, item.x2 * w, item.y2 * h, item.color, item.width);
      }
    }
  }

  function applyCustomEventToCanvas(context, width, height, rawEvent) {
    if (!context) return false;
    const w = Number(width);
    const h = Number(height);
    if (!Number.isFinite(w) || !Number.isFinite(h) || w <= 0 || h <= 0) return false;

    const payload = validateCustomEventPayload(rawEvent);
    if (!payload) return false;

    if (payload.type === 'draw_line') {
      drawPenSegment(
        context,
        payload.x1 * w,
        payload.y1 * h,
        payload.x2 * w,
        payload.y2 * h,
        payload.color,
        payload.width
      );
      return true;
    }
    if (payload.type === 'sync_history') {
      renderAnnotateHistory(context, w, h, payload.history);
      return true;
    }
    if (payload.type === 'clear') {
      context.clearRect(0, 0, w, h);
      return true;
    }
    return false;
  }

  return {
    STAGE_WIDTH,
    STAGE_HEIGHT,
    PAD_MODES,
    TOOLS,
    ALLOWED_TOOLS,
    ALLOWED_COLORS,
    ALLOWED_WIDTHS,
    DEFAULT_COLOR,
    DEFAULT_WIDTH,
    parseInitialPadMode,
    clampNorm,
    sanitizeColor,
    sanitizeWidth,
    sanitizeStrokeItem,
    buildDrawLinePayload,
    buildSyncHistoryPayload,
    buildClearPayload,
    validateCustomEventPayload,
    computeStageLayout,
    clientToNormalizedStage,
    shouldRunAnnotateAutoSync,
    shouldClearOverlayAnnotations,
    createAnnotateHistory,
    drawPenSegment,
    drawArrow,
    drawRect,
    drawEllipse,
    renderAnnotateHistory,
    applyCustomEventToCanvas
  };
});

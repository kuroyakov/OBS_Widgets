/**
 * ChatCanvas/js/blur.js
 * 矩形正規化・ピクセル化ボカシ焼き込み・合成パイプラインおよび履歴管理。
 * ブラウザ (window.ChatCanvasBlur) と Node.js (CommonJS) の双方で利用可能な純粋ロジック。
 */
(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) {
    module.exports = api;
  }
  if (root) {
    root.ChatCanvasBlur = api;
  }
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  const MIN_BLOCK_SIZE = 20;
  const DEFAULT_MIN_RECT_NORM = 0.005;
  const BLUR_MODES = Object.freeze({
    HIDE: 'hide',
    REVEAL: 'reveal'
  });

  function clamp01(value) {
    if (typeof value !== 'number' || !Number.isFinite(value)) return NaN;
    if (value < 0) return 0;
    if (value > 1) return 1;
    return value;
  }

  /**
   * 合成モードを検証・解決する。
   * undefined / null は後方互換として 'hide' を返し、それ以外の不正値は Error を送出する。
   */
  function resolveBlurMode(mode) {
    if (mode === undefined || mode === null) {
      return BLUR_MODES.HIDE;
    }
    if (mode === BLUR_MODES.HIDE || mode === BLUR_MODES.REVEAL) {
      return mode;
    }
    throw new Error(`Invalid blur mode: ${String(mode)}`);
  }

  /**
   * 画像サイズからピクセル化ブロックサイズを算出する。
   * 裁定仕様: blockSize = max(20, round(min(width, height) / 40))
   */
  function computeBlockSize(width, height) {
    const w = Number(width);
    const h = Number(height);
    if (!Number.isFinite(w) || !Number.isFinite(h) || w <= 0 || h <= 0) {
      return MIN_BLOCK_SIZE;
    }
    return Math.max(MIN_BLOCK_SIZE, Math.round(Math.min(w, h) / 40));
  }

  /**
   * 2 点の正規化座標から [0, 1] クランプ済み矩形 {x, y, width, height} を生成する。
   * 極小ドラッグや不正値は null を返す。
   */
  function normalizeRect(x1, y1, x2, y2, minSize) {
    const threshold = typeof minSize === 'number' && Number.isFinite(minSize) && minSize >= 0
      ? minSize
      : DEFAULT_MIN_RECT_NORM;
    const cx1 = clamp01(x1);
    const cy1 = clamp01(y1);
    const cx2 = clamp01(x2);
    const cy2 = clamp01(y2);
    if (Number.isNaN(cx1) || Number.isNaN(cy1) || Number.isNaN(cx2) || Number.isNaN(cy2)) {
      return null;
    }
    const x = Math.min(cx1, cx2);
    const y = Math.min(cy1, cy2);
    const width = Math.abs(cx2 - cx1);
    const height = Math.abs(cy2 - cy1);
    if (width < threshold || height < threshold) {
      return null;
    }
    return { x, y, width, height };
  }

  /**
   * 正規化矩形をキャンバス内の整数ピクセル領域 {sx, sy, sw, sh} へ変換する。
   * rounding:
   * - 'outward'（既定・hide 用）: 外側寄せ（floor / ceil）で隠し漏れを防ぐ。
   * - 'inward'（reveal 用）: 内側寄せ（ceil / floor）で元画像の矩形外漏洩を防ぐ。
   */
  function rectToPixelBox(rect, canvasWidth, canvasHeight, rounding) {
    const mode = (rounding === undefined || rounding === null) ? 'outward' : rounding;
    if (mode !== 'outward' && mode !== 'inward') {
      throw new Error(`Invalid rounding mode: ${String(rounding)}`);
    }
    if (!rect || typeof rect !== 'object') return null;
    const cw = Math.floor(Number(canvasWidth));
    const ch = Math.floor(Number(canvasHeight));
    if (!Number.isFinite(cw) || !Number.isFinite(ch) || cw <= 0 || ch <= 0) {
      return null;
    }
    const rawX = rect.x;
    const rawY = rect.y;
    const rawW = rect.width;
    const rawH = rect.height;
    if (
      typeof rawX !== 'number' || !Number.isFinite(rawX) ||
      typeof rawY !== 'number' || !Number.isFinite(rawY) ||
      typeof rawW !== 'number' || !Number.isFinite(rawW) ||
      typeof rawH !== 'number' || !Number.isFinite(rawH)
    ) {
      return null;
    }
    if (rawW <= 0 || rawH <= 0) {
      return null;
    }
    const x1 = clamp01(rawX);
    const y1 = clamp01(rawY);
    const x2 = clamp01(rawX + rawW);
    const y2 = clamp01(rawY + rawH);
    if (x2 <= x1 || y2 <= y1) {
      return null;
    }
    let sx;
    let sy;
    let ex;
    let ey;
    if (mode === 'inward') {
      sx = Math.max(0, Math.min(cw, Math.ceil(x1 * cw)));
      sy = Math.max(0, Math.min(ch, Math.ceil(y1 * ch)));
      ex = Math.max(sx, Math.min(cw, Math.floor(x2 * cw)));
      ey = Math.max(sy, Math.min(ch, Math.floor(y2 * ch)));
    } else {
      sx = Math.max(0, Math.min(cw, Math.floor(x1 * cw)));
      sy = Math.max(0, Math.min(ch, Math.floor(y1 * ch)));
      ex = Math.max(sx, Math.min(cw, Math.ceil(x2 * cw)));
      ey = Math.max(sy, Math.min(ch, Math.ceil(y2 * ch)));
    }
    const sw = ex - sx;
    const sh = ey - sy;
    if (sw <= 0 || sh <= 0) return null;
    return { sx, sy, sw, sh };
  }

  /**
   * Canvas 経路と RGBA 配列経路で共通使用する合成計画を生成する。
   * モード解決・丸め方向決定・整数ピクセル領域変換を単一関数へ集約する。
   */
  function buildCompositionPlan(rects, canvasWidth, canvasHeight, mode) {
    const resolvedMode = resolveBlurMode(mode);
    const rounding = resolvedMode === BLUR_MODES.REVEAL ? 'inward' : 'outward';
    const list = Array.isArray(rects) ? rects : [];
    const boxes = [];
    for (let i = 0; i < list.length; i++) {
      const box = rectToPixelBox(list[i], canvasWidth, canvasHeight, rounding);
      if (box) {
        boxes.push(box);
      }
    }
    return { mode: resolvedMode, rounding, boxes };
  }

  function defaultCreateCanvas(width, height) {
    if (typeof document === 'undefined' || !document.createElement) {
      throw new Error('Canvas factory is required in non-DOM environments');
    }
    const canvas = document.createElement('canvas');
    canvas.width = width;
    canvas.height = height;
    return canvas;
  }

  function pixelateBoxOnCanvas(ctx, canvasWidth, canvasHeight, box, options) {
    if (!box) return false;
    const opts = options || {};
    const createCanvas = typeof opts.createCanvas === 'function'
      ? opts.createCanvas
      : defaultCreateCanvas;
    const blockSize = (typeof opts.blockSize === 'number' && opts.blockSize >= MIN_BLOCK_SIZE)
      ? Math.round(opts.blockSize)
      : computeBlockSize(canvasWidth, canvasHeight);

    const smallW = Math.max(1, Math.floor(box.sw / blockSize));
    const smallH = Math.max(1, Math.floor(box.sh / blockSize));

    const tempCanvas = createCanvas(smallW, smallH);
    const tempCtx = tempCanvas.getContext('2d');
    tempCtx.imageSmoothingEnabled = true;
    tempCtx.clearRect(0, 0, smallW, smallH);
    tempCtx.drawImage(
      ctx.canvas,
      box.sx, box.sy, box.sw, box.sh,
      0, 0, smallW, smallH
    );

    ctx.save();
    ctx.imageSmoothingEnabled = false;
    ctx.drawImage(
      tempCanvas,
      0, 0, smallW, smallH,
      box.sx, box.sy, box.sw, box.sh
    );
    ctx.restore();
    return true;
  }

  /**
   * 2 段階ピクセル化（縮小 -> 最近傍拡大）で指定矩形を Canvas へ不可逆焼き込みする。
   */
  function pixelateRegion(ctx, canvasWidth, canvasHeight, rect, options) {
    const box = rectToPixelBox(rect, canvasWidth, canvasHeight, 'outward');
    return pixelateBoxOnCanvas(ctx, canvasWidth, canvasHeight, box, options);
  }

  function pixelateBoxInImageData(rgba, width, height, box, blockSizeOverride) {
    if (!box) return false;
    const blockSize = (typeof blockSizeOverride === 'number' && blockSizeOverride >= MIN_BLOCK_SIZE)
      ? Math.round(blockSizeOverride)
      : computeBlockSize(width, height);
    const smallW = Math.max(1, Math.floor(box.sw / blockSize));
    const smallH = Math.max(1, Math.floor(box.sh / blockSize));

    for (let gy = 0; gy < smallH; gy++) {
      const y0 = box.sy + Math.floor((gy * box.sh) / smallH);
      const y1 = box.sy + Math.floor(((gy + 1) * box.sh) / smallH);
      for (let gx = 0; gx < smallW; gx++) {
        const x0 = box.sx + Math.floor((gx * box.sw) / smallW);
        const x1 = box.sx + Math.floor(((gx + 1) * box.sw) / smallW);
        let r = 0;
        let g = 0;
        let b = 0;
        let a = 0;
        let count = 0;
        for (let py = y0; py < y1; py++) {
          for (let px = x0; px < x1; px++) {
            const idx = (py * width + px) * 4;
            r += rgba[idx];
            g += rgba[idx + 1];
            b += rgba[idx + 2];
            a += rgba[idx + 3];
            count++;
          }
        }
        if (count === 0) continue;
        const avgR = Math.round(r / count);
        const avgG = Math.round(g / count);
        const avgB = Math.round(b / count);
        const avgA = Math.round(a / count);
        for (let py = y0; py < y1; py++) {
          for (let px = x0; px < x1; px++) {
            const idx = (py * width + px) * 4;
            rgba[idx] = avgR;
            rgba[idx + 1] = avgG;
            rgba[idx + 2] = avgB;
            rgba[idx + 3] = avgA;
          }
        }
      }
    }
    return true;
  }

  /**
   * RGBA ピクセル配列に対して同等のブロック平均ピクセル化を適用する（純粋関数・テスト検証用）。
   */
  function pixelateImageData(rgba, width, height, rect, blockSizeOverride) {
    const box = rectToPixelBox(rect, width, height, 'outward');
    return pixelateBoxInImageData(rgba, width, height, box, blockSizeOverride);
  }

  /**
   * RGBA ピクセル配列に対して hide / reveal モードの合成を適用した新しい Uint8ClampedArray を返す。
   * buildCompositionPlan() を composeFinalCanvas() と共有し、境界丸めとモード解釈を一致させる。
   */
  function composeImageData(rgba, width, height, rects, options) {
    const cw = Math.floor(Number(width));
    const ch = Math.floor(Number(height));
    if (!Number.isFinite(cw) || !Number.isFinite(ch) || cw <= 0 || ch <= 0) {
      throw new Error('Invalid image dimensions');
    }
    const expectedLen = cw * ch * 4;
    if (!rgba || typeof rgba.length !== 'number' || rgba.length < expectedLen) {
      throw new Error('Invalid RGBA buffer');
    }

    const opts = options || {};
    const plan = buildCompositionPlan(rects, cw, ch, opts.mode);
    const src = rgba instanceof Uint8ClampedArray ? rgba : new Uint8ClampedArray(rgba);
    const out = new Uint8ClampedArray(src);

    if (plan.mode === BLUR_MODES.HIDE) {
      for (let i = 0; i < plan.boxes.length; i++) {
        pixelateBoxInImageData(out, cw, ch, plan.boxes[i], opts.blockSize);
      }
      return out;
    }

    // reveal モード: 全面ボカシを生成し、inward 変換済み矩形領域のみ元画像から上書き
    pixelateBoxInImageData(out, cw, ch, { sx: 0, sy: 0, sw: cw, sh: ch }, opts.blockSize);
    for (let i = 0; i < plan.boxes.length; i++) {
      const box = plan.boxes[i];
      for (let py = box.sy; py < box.sy + box.sh; py++) {
        const rowStart = (py * cw + box.sx) * 4;
        const rowEnd = rowStart + box.sw * 4;
        out.set(src.subarray(rowStart, rowEnd), rowStart);
      }
    }
    return out;
  }

  /**
   * 土台レイヤー + ボカシ矩形レイヤー (+ 将来のオーバーレイ要素レイヤー) を単一 Canvas へ合成する。
   * 共有 POST 時は必ずこの関数の出力のみを送信する。
   */
  function composeFinalCanvas(layers, options) {
    if (!layers || !layers.baseImage) {
      throw new Error('baseImage is required');
    }
    const baseImage = layers.baseImage;
    const width = Math.floor(Number(
      (options && options.width) || baseImage.naturalWidth || baseImage.width || 0
    ));
    const height = Math.floor(Number(
      (options && options.height) || baseImage.naturalHeight || baseImage.height || 0
    ));
    if (!Number.isFinite(width) || !Number.isFinite(height) || width <= 0 || height <= 0) {
      throw new Error('Invalid baseImage dimensions');
    }

    // Canvas 破壊前にモード検証とピクセルボックス変換を完了させる
    const plan = buildCompositionPlan(layers.blurRects, width, height, layers.mode);

    const opts = options || {};
    const createCanvas = typeof opts.createCanvas === 'function'
      ? opts.createCanvas
      : defaultCreateCanvas;

    const outCanvas = opts.targetCanvas || createCanvas(width, height);
    if (outCanvas.width !== width) outCanvas.width = width;
    if (outCanvas.height !== height) outCanvas.height = height;

    const ctx = outCanvas.getContext('2d');
    ctx.clearRect(0, 0, width, height);
    ctx.drawImage(baseImage, 0, 0, width, height);

    if (plan.mode === BLUR_MODES.HIDE) {
      for (let i = 0; i < plan.boxes.length; i++) {
        pixelateBoxOnCanvas(ctx, width, height, plan.boxes[i], opts);
      }
    } else {
      // reveal モード: 全面ボカシを生成し、inward 変換済み矩形領域のみ元画像から上書き
      pixelateBoxOnCanvas(ctx, width, height, { sx: 0, sy: 0, sw: width, sh: height }, opts);

      const natW = Math.floor(Number(baseImage.naturalWidth || baseImage.width || 0));
      const natH = Math.floor(Number(baseImage.naturalHeight || baseImage.height || 0));
      const sameDimensions = natW === width && natH === height;

      for (let i = 0; i < plan.boxes.length; i++) {
        const box = plan.boxes[i];
        if (sameDimensions) {
          ctx.save();
          ctx.imageSmoothingEnabled = false;
          ctx.drawImage(
            baseImage,
            box.sx, box.sy, box.sw, box.sh,
            box.sx, box.sy, box.sw, box.sh
          );
          ctx.restore();
        } else {
          ctx.save();
          ctx.beginPath();
          ctx.rect(box.sx, box.sy, box.sw, box.sh);
          ctx.clip();
          ctx.drawImage(baseImage, 0, 0, width, height);
          ctx.restore();
        }
      }
    }

    // 将来の拡張ポイント: 付箋・貼り付け画像レイヤーの描画
    const overlayItems = Array.isArray(layers.overlayItems) ? layers.overlayItems : [];
    if (overlayItems.length > 0 && typeof opts.renderOverlayItem === 'function') {
      for (let i = 0; i < overlayItems.length; i++) {
        opts.renderOverlayItem(ctx, overlayItems[i], width, height);
      }
    }

    return outCanvas;
  }

  /**
   * ボカシ矩形の Undo / Redo / 全解除を管理する履歴ストア。
   */
  function createBlurHistory() {
    let rects = [];
    let redoStack = [];

    function cloneRect(r) {
      return { x: r.x, y: r.y, width: r.width, height: r.height };
    }

    return {
      push(rect) {
        if (!rect) return false;
        const normalized = normalizeRect(
          rect.x,
          rect.y,
          rect.x + rect.width,
          rect.y + rect.height,
          0
        );
        if (!normalized || normalized.width <= 0 || normalized.height <= 0) {
          return false;
        }
        rects.push(normalized);
        redoStack = [];
        return true;
      },
      undo() {
        if (rects.length === 0) return null;
        const popped = rects.pop();
        redoStack.push(popped);
        return cloneRect(popped);
      },
      redo() {
        if (redoStack.length === 0) return null;
        const restored = redoStack.pop();
        rects.push(restored);
        return cloneRect(restored);
      },
      clear() {
        const hadAny = rects.length > 0 || redoStack.length > 0;
        rects = [];
        redoStack = [];
        return hadAny;
      },
      getRects() {
        return rects.map(cloneRect);
      },
      canUndo() {
        return rects.length > 0;
      },
      canRedo() {
        return redoStack.length > 0;
      },
      count() {
        return rects.length;
      }
    };
  }

  return {
    MIN_BLOCK_SIZE,
    DEFAULT_MIN_RECT_NORM,
    BLUR_MODES,
    resolveBlurMode,
    computeBlockSize,
    normalizeRect,
    rectToPixelBox,
    buildCompositionPlan,
    pixelateRegion,
    pixelateImageData,
    composeImageData,
    composeFinalCanvas,
    createBlurHistory
  };
});

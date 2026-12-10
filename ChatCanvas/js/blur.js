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

  function clamp01(value) {
    if (typeof value !== 'number' || !Number.isFinite(value)) return NaN;
    if (value < 0) return 0;
    if (value > 1) return 1;
    return value;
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
   */
  function rectToPixelBox(rect, canvasWidth, canvasHeight) {
    if (!rect || typeof rect !== 'object') return null;
    const cw = Math.floor(Number(canvasWidth));
    const ch = Math.floor(Number(canvasHeight));
    if (!Number.isFinite(cw) || !Number.isFinite(ch) || cw <= 0 || ch <= 0) {
      return null;
    }
    const rx = clamp01(rect.x);
    const ry = clamp01(rect.y);
    const rw = clamp01(rect.width);
    const rh = clamp01(rect.height);
    if (Number.isNaN(rx) || Number.isNaN(ry) || Number.isNaN(rw) || Number.isNaN(rh)) {
      return null;
    }
    const sx = Math.max(0, Math.min(cw, Math.floor(rx * cw)));
    const sy = Math.max(0, Math.min(ch, Math.floor(ry * ch)));
    const ex = Math.max(sx, Math.min(cw, Math.ceil((rx + rw) * cw)));
    const ey = Math.max(sy, Math.min(ch, Math.ceil((ry + rh) * ch)));
    const sw = ex - sx;
    const sh = ey - sy;
    if (sw <= 0 || sh <= 0) return null;
    return { sx, sy, sw, sh };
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

  /**
   * 2 段階ピクセル化（縮小 -> 最近傍拡大）で指定矩形を Canvas へ不可逆焼き込みする。
   */
  function pixelateRegion(ctx, canvasWidth, canvasHeight, rect, options) {
    const box = rectToPixelBox(rect, canvasWidth, canvasHeight);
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
   * RGBA ピクセル配列に対して同等のブロック平均ピクセル化を適用する（純粋関数・テスト検証用）。
   */
  function pixelateImageData(rgba, width, height, rect, blockSizeOverride) {
    const box = rectToPixelBox(rect, width, height);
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

    const blurRects = Array.isArray(layers.blurRects) ? layers.blurRects : [];
    for (let i = 0; i < blurRects.length; i++) {
      pixelateRegion(ctx, width, height, blurRects[i], opts);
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
    computeBlockSize,
    normalizeRect,
    rectToPixelBox,
    pixelateRegion,
    pixelateImageData,
    composeFinalCanvas,
    createBlurHistory
  };
});

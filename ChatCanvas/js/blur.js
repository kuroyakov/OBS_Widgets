/**
 * ChatCanvas/js/blur.js
 * 矩形正規化・ボカシ／単色塗りつぶし焼き込み・合成パイプラインおよび履歴管理。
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
  const BLUR_STYLES = Object.freeze({
    MOSAIC: 'mosaic',
    BLUR: 'blur',
    SOLID: 'solid'
  });
  const DEFAULT_SOLID_COLOR = '#0f172a';
  const BOX_BLUR_PASSES = 2;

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
   * マスク方式を検証・解決する。
   * undefined / null は後方互換および既定値として 'mosaic' を返し、それ以外の不正値は Error を送出する（Fail-Closed）。
   */
  function resolveBlurStyle(style) {
    if (style === undefined || style === null) {
      return BLUR_STYLES.MOSAIC;
    }
    if (
      style === BLUR_STYLES.MOSAIC ||
      style === BLUR_STYLES.BLUR ||
      style === BLUR_STYLES.SOLID
    ) {
      return style;
    }
    throw new Error(`Invalid blur style: ${String(style)}`);
  }

  /**
   * 6 桁 HEX カラー (#rrggbb) を検証し RGB へ変換する（完全不透明強制）。
   */
  function resolveSolidColor(color) {
    const raw = (color === undefined || color === null) ? DEFAULT_SOLID_COLOR : color;
    if (typeof raw !== 'string' || !/^#[0-9a-fA-F]{6}$/.test(raw)) {
      throw new Error(`Invalid solid color: ${String(raw)}`);
    }
    const hex = raw.toLowerCase();
    return {
      hex,
      r: parseInt(hex.slice(1, 3), 16),
      g: parseInt(hex.slice(3, 5), 16),
      b: parseInt(hex.slice(5, 7), 16)
    };
  }

  function resolveBlockSize(width, height, blockSizeOverride) {
    if (
      typeof blockSizeOverride === 'number' &&
      Number.isFinite(blockSizeOverride) &&
      blockSizeOverride >= MIN_BLOCK_SIZE
    ) {
      return Math.round(blockSizeOverride);
    }
    return computeBlockSize(width, height);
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
   * モード解決・方式解決・丸め方向決定・整数ピクセル領域変換を単一関数へ集約する。
   */
  function buildCompositionPlan(rects, canvasWidth, canvasHeight, mode, style) {
    const resolvedMode = resolveBlurMode(mode);
    const resolvedStyle = resolveBlurStyle(style);
    const rounding = resolvedMode === BLUR_MODES.REVEAL ? 'inward' : 'outward';
    const list = Array.isArray(rects) ? rects : [];
    const boxes = [];
    for (let i = 0; i < list.length; i++) {
      const box = rectToPixelBox(list[i], canvasWidth, canvasHeight, rounding);
      if (box) {
        boxes.push(box);
      }
    }
    return { mode: resolvedMode, style: resolvedStyle, rounding, boxes };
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
    const blockSize = resolveBlockSize(canvasWidth, canvasHeight, opts.blockSize);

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
   * 縮小グリッド上の RGBA 配列にエッジクランプ付き分離型 Box Blur（半径 r = 1、水平＋垂直）を適用する。
   */
  function applySeparableBoxBlur(rgba, width, height, passes) {
    const numPasses = typeof passes === 'number' && passes > 0 ? Math.floor(passes) : BOX_BLUR_PASSES;
    const tmp = new Uint8ClampedArray(width * height * 4);

    for (let pass = 0; pass < numPasses; pass++) {
      // 水平パス: rgba -> tmp
      for (let y = 0; y < height; y++) {
        const rowOffset = y * width;
        for (let x = 0; x < width; x++) {
          const xL = x > 0 ? x - 1 : 0;
          const xR = x < width - 1 ? x + 1 : width - 1;
          const iL = (rowOffset + xL) * 4;
          const iC = (rowOffset + x) * 4;
          const iR = (rowOffset + xR) * 4;
          tmp[iC] = Math.round((rgba[iL] + rgba[iC] + rgba[iR]) / 3);
          tmp[iC + 1] = Math.round((rgba[iL + 1] + rgba[iC + 1] + rgba[iR + 1]) / 3);
          tmp[iC + 2] = Math.round((rgba[iL + 2] + rgba[iC + 2] + rgba[iR + 2]) / 3);
          tmp[iC + 3] = Math.round((rgba[iL + 3] + rgba[iC + 3] + rgba[iR + 3]) / 3);
        }
      }

      // 垂直パス: tmp -> rgba
      for (let y = 0; y < height; y++) {
        const yU = y > 0 ? y - 1 : 0;
        const yD = y < height - 1 ? y + 1 : height - 1;
        const rowU = yU * width;
        const rowC = y * width;
        const rowD = yD * width;
        for (let x = 0; x < width; x++) {
          const iU = (rowU + x) * 4;
          const iC = (rowC + x) * 4;
          const iD = (rowD + x) * 4;
          rgba[iC] = Math.round((tmp[iU] + tmp[iC] + tmp[iD]) / 3);
          rgba[iC + 1] = Math.round((tmp[iU + 1] + tmp[iC + 1] + tmp[iD + 1]) / 3);
          rgba[iC + 2] = Math.round((tmp[iU + 2] + tmp[iC + 2] + tmp[iD + 2]) / 3);
          rgba[iC + 3] = Math.round((tmp[iU + 3] + tmp[iC + 3] + tmp[iD + 3]) / 3);
        }
      }
    }
  }

  /**
   * 不可逆 2 段構成（段階的 1/2 縮小 -> 縮小グリッド 2 パス Box Blur -> 1px 複製パディング付きバイリニア拡大）で
   * 指定矩形へブラーを焼き込む。ctx.filter には一切依存しない（Fail-Closed）。
   */
  function blurBoxOnCanvas(ctx, canvasWidth, canvasHeight, box, options) {
    if (!box) return false;
    const opts = options || {};
    const createCanvas = typeof opts.createCanvas === 'function'
      ? opts.createCanvas
      : defaultCreateCanvas;
    const blockSize = resolveBlockSize(canvasWidth, canvasHeight, opts.blockSize);

    const smallW = Math.max(1, Math.floor(box.sw / blockSize));
    const smallH = Math.max(1, Math.floor(box.sh / blockSize));

    // 1. 段階的 1/2 縮小（ステップダウン）でエリア平均に近いダウンサンプリングを行う
    let srcCanvas = ctx.canvas;
    let srcX = box.sx;
    let srcY = box.sy;
    let curW = box.sw;
    let curH = box.sh;

    while (curW > smallW * 2 || curH > smallH * 2) {
      const nextW = Math.max(smallW, Math.ceil(curW / 2));
      const nextH = Math.max(smallH, Math.ceil(curH / 2));
      const stepCanvas = createCanvas(nextW, nextH);
      const stepCtx = stepCanvas.getContext('2d');
      stepCtx.imageSmoothingEnabled = true;
      stepCtx.clearRect(0, 0, nextW, nextH);
      stepCtx.drawImage(srcCanvas, srcX, srcY, curW, curH, 0, 0, nextW, nextH);
      srcCanvas = stepCanvas;
      srcX = 0;
      srcY = 0;
      curW = nextW;
      curH = nextH;
    }

    const smallCanvas = createCanvas(smallW, smallH);
    const smallCtx = smallCanvas.getContext('2d');
    smallCtx.imageSmoothingEnabled = true;
    smallCtx.clearRect(0, 0, smallW, smallH);
    smallCtx.drawImage(srcCanvas, srcX, srcY, curW, curH, 0, 0, smallW, smallH);

    // 2. 縮小グリッド上で 2 パス分離型 Box Blur（getImageData / putImageData 失敗時は例外送出）
    if (typeof smallCtx.getImageData !== 'function') {
      throw new Error('Canvas 2D context must support getImageData for blur');
    }
    const smallImageData = smallCtx.getImageData(0, 0, smallW, smallH);
    if (!smallImageData || !smallImageData.data || smallImageData.data.length < smallW * smallH * 4) {
      throw new Error('Failed to read image data for blur');
    }
    applySeparableBoxBlur(smallImageData.data, smallW, smallH, BOX_BLUR_PASSES);

    // 3. 四辺 1px 複製パディングキャンバスを生成してエッジブリードを構造的に排除
    const padW = smallW + 2;
    const padH = smallH + 2;
    const paddedCanvas = createCanvas(padW, padH);
    const paddedCtx = paddedCanvas.getContext('2d');
    if (typeof paddedCtx.putImageData !== 'function') {
      throw new Error('Canvas 2D context must support putImageData for blur');
    }
    let paddedImageData;
    if (typeof paddedCtx.createImageData === 'function') {
      paddedImageData = paddedCtx.createImageData(padW, padH);
    } else if (typeof paddedCtx.getImageData === 'function') {
      paddedImageData = paddedCtx.getImageData(0, 0, padW, padH);
    } else {
      throw new Error('Canvas 2D context must support createImageData or getImageData for blur');
    }
    if (!paddedImageData || !paddedImageData.data || paddedImageData.data.length < padW * padH * 4) {
      throw new Error('Failed to allocate padded image data for blur');
    }

    const srcData = smallImageData.data;
    const dstData = paddedImageData.data;
    for (let py = 0; py < padH; py++) {
      const cy = Math.max(0, Math.min(smallH - 1, py - 1));
      for (let px = 0; px < padW; px++) {
        const cx = Math.max(0, Math.min(smallW - 1, px - 1));
        const sIdx = (cy * smallW + cx) * 4;
        const dIdx = (py * padW + px) * 4;
        dstData[dIdx] = srcData[sIdx];
        dstData[dIdx + 1] = srcData[sIdx + 1];
        dstData[dIdx + 2] = srcData[sIdx + 2];
        dstData[dIdx + 3] = srcData[sIdx + 3];
      }
    }
    paddedCtx.putImageData(paddedImageData, 0, 0);

    // 4. ctx.clip() で box 内に厳密限定しつつバイリニア拡大
    ctx.save();
    ctx.beginPath();
    ctx.rect(box.sx, box.sy, box.sw, box.sh);
    ctx.clip();
    ctx.imageSmoothingEnabled = true;
    ctx.drawImage(
      paddedCanvas,
      1, 1, smallW, smallH,
      box.sx, box.sy, box.sw, box.sh
    );
    ctx.restore();
    return true;
  }

  /**
   * 完全不透明の単色で指定矩形を塗りつぶす。
   */
  function fillSolidBoxOnCanvas(ctx, box, options) {
    if (!box) return false;
    const color = resolveSolidColor(options && options.solidColor);
    ctx.save();
    ctx.globalAlpha = 1;
    ctx.globalCompositeOperation = 'source-over';
    ctx.fillStyle = color.hex;
    ctx.fillRect(box.sx, box.sy, box.sw, box.sh);
    ctx.restore();
    return true;
  }

  function applyStyleBoxOnCanvas(ctx, canvasWidth, canvasHeight, box, style, options) {
    if (style === BLUR_STYLES.BLUR) {
      return blurBoxOnCanvas(ctx, canvasWidth, canvasHeight, box, options);
    }
    if (style === BLUR_STYLES.SOLID) {
      return fillSolidBoxOnCanvas(ctx, box, options);
    }
    return pixelateBoxOnCanvas(ctx, canvasWidth, canvasHeight, box, options);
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
    const blockSize = resolveBlockSize(width, height, blockSizeOverride);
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
   * RGBA ピクセル配列に対して ブロック平均縮小 -> 2 パス Box Blur -> 端クランプ双線形補間拡大 を適用する。
   * box 外のピクセルは一切変更しない。
   */
  function blurBoxInImageData(rgba, width, height, box, blockSizeOverride) {
    if (!box) return false;
    const blockSize = resolveBlockSize(width, height, blockSizeOverride);
    const smallW = Math.max(1, Math.floor(box.sw / blockSize));
    const smallH = Math.max(1, Math.floor(box.sh / blockSize));
    const small = new Uint8ClampedArray(smallW * smallH * 4);

    // 1. ブロック平均で縮小バッファを生成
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
        const sIdx = (gy * smallW + gx) * 4;
        if (count > 0) {
          small[sIdx] = Math.round(r / count);
          small[sIdx + 1] = Math.round(g / count);
          small[sIdx + 2] = Math.round(b / count);
          small[sIdx + 3] = Math.round(a / count);
        }
      }
    }

    // 2. 縮小グリッド上で 2 パス分離型 Box Blur
    applySeparableBoxBlur(small, smallW, smallH, BOX_BLUR_PASSES);

    // 3. 端クランプ双線形補間で box 内のみ上書き
    for (let dy = 0; dy < box.sh; dy++) {
      const sy = Math.max(0, Math.min(smallH - 1, ((dy + 0.5) * smallH) / box.sh - 0.5));
      const y0 = Math.floor(sy);
      const y1 = Math.min(smallH - 1, y0 + 1);
      const fy = sy - y0;
      const invFy = 1 - fy;
      const dstRow = (box.sy + dy) * width + box.sx;

      for (let dx = 0; dx < box.sw; dx++) {
        const sx = Math.max(0, Math.min(smallW - 1, ((dx + 0.5) * smallW) / box.sw - 0.5));
        const x0 = Math.floor(sx);
        const x1 = Math.min(smallW - 1, x0 + 1);
        const fx = sx - x0;
        const invFx = 1 - fx;

        const i00 = (y0 * smallW + x0) * 4;
        const i10 = (y0 * smallW + x1) * 4;
        const i01 = (y1 * smallW + x0) * 4;
        const i11 = (y1 * smallW + x1) * 4;
        const dIdx = (dstRow + dx) * 4;

        for (let c = 0; c < 4; c++) {
          const top = small[i00 + c] * invFx + small[i10 + c] * fx;
          const bot = small[i01 + c] * invFx + small[i11 + c] * fx;
          rgba[dIdx + c] = Math.round(top * invFy + bot * fy);
        }
      }
    }
    return true;
  }

  /**
   * RGBA ピクセル配列の指定矩形を完全不透明の単色で塗りつぶす。
   */
  function fillSolidBoxInImageData(rgba, width, height, box, solidColor) {
    if (!box) return false;
    const color = resolveSolidColor(solidColor);
    const yEnd = box.sy + box.sh;
    const xEnd = box.sx + box.sw;
    for (let py = box.sy; py < yEnd; py++) {
      const rowOffset = py * width;
      for (let px = box.sx; px < xEnd; px++) {
        const idx = (rowOffset + px) * 4;
        rgba[idx] = color.r;
        rgba[idx + 1] = color.g;
        rgba[idx + 2] = color.b;
        rgba[idx + 3] = 255;
      }
    }
    return true;
  }

  function applyStyleBoxInImageData(rgba, width, height, box, style, opts) {
    if (style === BLUR_STYLES.BLUR) {
      return blurBoxInImageData(rgba, width, height, box, opts.blockSize);
    }
    if (style === BLUR_STYLES.SOLID) {
      return fillSolidBoxInImageData(rgba, width, height, box, opts.solidColor);
    }
    return pixelateBoxInImageData(rgba, width, height, box, opts.blockSize);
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
    const plan = buildCompositionPlan(rects, cw, ch, opts.mode, opts.style);
    if (plan.style === BLUR_STYLES.SOLID) {
      resolveSolidColor(opts.solidColor);
    }
    const src = rgba instanceof Uint8ClampedArray ? rgba : new Uint8ClampedArray(rgba);
    const out = new Uint8ClampedArray(src);

    if (plan.mode === BLUR_MODES.HIDE) {
      for (let i = 0; i < plan.boxes.length; i++) {
        applyStyleBoxInImageData(out, cw, ch, plan.boxes[i], plan.style, opts);
      }
      return out;
    }

    // reveal モード: 全面を選択方式でマスクし、inward 変換済み矩形領域のみ元画像から上書き
    applyStyleBoxInImageData(out, cw, ch, { sx: 0, sy: 0, sw: cw, sh: ch }, plan.style, opts);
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

    // Canvas 破壊前にモード・方式検証とピクセルボックス変換を完了させる
    const plan = buildCompositionPlan(layers.blurRects, width, height, layers.mode, layers.style);

    const opts = options || {};
    if (plan.style === BLUR_STYLES.SOLID) {
      resolveSolidColor(opts.solidColor);
    }
    const createCanvas = typeof opts.createCanvas === 'function'
      ? opts.createCanvas
      : defaultCreateCanvas;

    const outCanvas = opts.targetCanvas || createCanvas(width, height);
    if (outCanvas.width !== width) outCanvas.width = width;
    if (outCanvas.height !== height) outCanvas.height = height;

    const ctx = outCanvas.getContext('2d');
    ctx.globalAlpha = 1;
    ctx.globalCompositeOperation = 'source-over';
    ctx.clearRect(0, 0, width, height);

    if (plan.mode === BLUR_MODES.HIDE) {
      ctx.drawImage(baseImage, 0, 0, width, height);
      for (let i = 0; i < plan.boxes.length; i++) {
        applyStyleBoxOnCanvas(ctx, width, height, plan.boxes[i], plan.style, opts);
      }
    } else {
      // reveal モード: 全面を選択方式でマスクし、inward 変換済み矩形領域のみ元画像から上書き
      // reveal × solid では元画像を全面へ一度も描かず、単色全面塗りつぶしから直接開始する
      if (plan.style === BLUR_STYLES.SOLID) {
        fillSolidBoxOnCanvas(ctx, { sx: 0, sy: 0, sw: width, sh: height }, opts);
      } else {
        ctx.drawImage(baseImage, 0, 0, width, height);
        applyStyleBoxOnCanvas(ctx, width, height, { sx: 0, sy: 0, sw: width, sh: height }, plan.style, opts);
      }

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
    BLUR_STYLES,
    DEFAULT_SOLID_COLOR,
    resolveBlurMode,
    resolveBlurStyle,
    computeBlockSize,
    normalizeRect,
    rectToPixelBox,
    buildCompositionPlan,
    pixelateRegion,
    pixelateImageData,
    blurBoxOnCanvas,
    fillSolidBoxOnCanvas,
    blurBoxInImageData,
    fillSolidBoxInImageData,
    composeImageData,
    composeFinalCanvas,
    createBlurHistory
  };
});

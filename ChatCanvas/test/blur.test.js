'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const blur = require('../js/blur.js');

test('computeBlockSize follows max(20, round(min(w, h) / 40))', () => {
  assert.equal(blur.computeBlockSize(1920, 1080), 27);
  assert.equal(blur.computeBlockSize(1080, 1920), 27);
  assert.equal(blur.computeBlockSize(400, 300), 20);
  assert.equal(blur.computeBlockSize(0, 1080), 20);
  assert.equal(blur.computeBlockSize(-100, 500), 20);
});

test('normalizeRect clamps to [0, 1], handles reverse drag, and ignores tiny drags', () => {
  const r = blur.normalizeRect(0.8, 0.7, 0.2, 0.1);
  assert.ok(r);
  assert.ok(Math.abs(r.x - 0.2) < 1e-9);
  assert.ok(Math.abs(r.y - 0.1) < 1e-9);
  assert.ok(Math.abs(r.width - 0.6) < 1e-9);
  assert.ok(Math.abs(r.height - 0.6) < 1e-9);

  const clamped = blur.normalizeRect(-0.5, -0.2, 1.4, 1.8);
  assert.deepEqual(clamped, { x: 0, y: 0, width: 1, height: 1 });

  // 極小ドラッグは null
  assert.equal(blur.normalizeRect(0.5, 0.5, 0.501, 0.501), null);
  assert.equal(blur.normalizeRect(0.5, 0.5, 0.5, 0.9), null);
  assert.equal(blur.normalizeRect(NaN, 0, 1, 1), null);
});

test('pixelateImageData irreversibly destroys fine detail inside rect and preserves outside', () => {
  const width = 80;
  const height = 80;
  const rgba = new Uint8ClampedArray(width * height * 4);

  // 高周波の市松模様（文字の細部相当）を全面に描く
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const idx = (y * width + x) * 4;
      const val = ((x + y) % 2 === 0) ? 255 : 0;
      rgba[idx] = val;
      rgba[idx + 1] = val;
      rgba[idx + 2] = val;
      rgba[idx + 3] = 255;
    }
  }
  const before = new Uint8ClampedArray(rgba);

  // 中央 40x40 領域を blockSize=20 でピクセル化
  const ok = blur.pixelateImageData(rgba, width, height, { x: 0.25, y: 0.25, width: 0.5, height: 0.5 }, 20);
  assert.equal(ok, true);

  // 矩形内 (20..59, 20..59) は平均値付近（128）に潰れ、元の 0/255 コントラストが消失している
  let destroyedCount = 0;
  for (let y = 20; y < 60; y++) {
    for (let x = 20; x < 60; x++) {
      const idx = (y * width + x) * 4;
      assert.ok(rgba[idx] > 100 && rgba[idx] < 156, `pixel (${x},${y}) should be averaged, got ${rgba[idx]}`);
      if (rgba[idx] !== before[idx]) destroyedCount++;
    }
  }
  assert.equal(destroyedCount, 40 * 40);

  // 矩形外は 1 ピクセルも変化しない
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      if (x >= 20 && x < 60 && y >= 20 && y < 60) continue;
      const idx = (y * width + x) * 4;
      assert.equal(rgba[idx], before[idx]);
      assert.equal(rgba[idx + 1], before[idx + 1]);
      assert.equal(rgba[idx + 2], before[idx + 2]);
      assert.equal(rgba[idx + 3], before[idx + 3]);
    }
  }
});

test('composeFinalCanvas draws base layer, applies 2-stage pixelation with smoothing=false, and supports overlayItems hook', () => {
  const calls = [];
  function createMockCanvas(w, h) {
    const canvas = {
      width: w,
      height: h,
      _ctx: null,
      getContext() {
        if (!this._ctx) {
          const ctx = {
            canvas: this,
            imageSmoothingEnabled: true,
            clearRect(...args) { calls.push({ target: `${this.canvas.width}x${this.canvas.height}`, op: 'clearRect', args }); },
            save() { calls.push({ target: `${this.canvas.width}x${this.canvas.height}`, op: 'save' }); },
            restore() { calls.push({ target: `${this.canvas.width}x${this.canvas.height}`, op: 'restore' }); },
            drawImage(...args) {
              calls.push({
                target: `${this.canvas.width}x${this.canvas.height}`,
                op: 'drawImage',
                smoothing: this.imageSmoothingEnabled,
                argsCount: args.length,
                args: args.slice(1)
              });
            }
          };
          this._ctx = ctx;
        }
        return this._ctx;
      }
    };
    return canvas;
  }

  const baseImage = { naturalWidth: 1920, naturalHeight: 1080 };
  const overlayRendered = [];
  const out = blur.composeFinalCanvas(
    {
      baseImage,
      blurRects: [{ x: 0.1, y: 0.2, width: 0.2, height: 0.2 }],
      overlayItems: [{ type: 'note', text: 'future' }]
    },
    {
      createCanvas: createMockCanvas,
      renderOverlayItem: (_ctx, item, w, h) => overlayRendered.push({ item, w, h })
    }
  );

  assert.equal(out.width, 1920);
  assert.equal(out.height, 1080);

  // 2 段階目（拡大焼き込み）が imageSmoothingEnabled = false で呼ばれていること
  const upscaleCall = calls.find(c => c.target === '1920x1080' && c.op === 'drawImage' && c.argsCount === 9);
  assert.ok(upscaleCall, 'upscale drawImage should be called on output canvas');
  assert.equal(upscaleCall.smoothing, false);

  // 縮小用一時キャンバスは 1920*0.2=384 -> floor(384/27)=14, 1080*0.2=216 -> floor(216/27)=8
  const downscaleCall = calls.find(c => c.target === '14x8' && c.op === 'drawImage');
  assert.ok(downscaleCall, 'downscale drawImage should use 14x8 temp canvas');
  assert.equal(downscaleCall.smoothing, true);

  assert.equal(overlayRendered.length, 1);
  assert.equal(overlayRendered[0].item.type, 'note');
});

test('createBlurHistory supports push, undo, redo, clear, and defensive copies', () => {
  const h = blur.createBlurHistory();
  assert.equal(h.count(), 0);
  assert.equal(h.canUndo(), false);
  assert.equal(h.canRedo(), false);

  assert.equal(h.push({ x: 0.1, y: 0.1, width: 0.2, height: 0.2 }), true);
  assert.equal(h.push({ x: 0.5, y: 0.5, width: 0.3, height: 0.2 }), true);
  assert.equal(h.count(), 2);
  assert.equal(h.canUndo(), true);

  // 防御コピー確認
  const snapshot = h.getRects();
  snapshot[0].x = 0.99;
  assert.equal(h.getRects()[0].x, 0.1);

  const undone = h.undo();
  assert.ok(undone);
  assert.equal(h.count(), 1);
  assert.equal(h.canRedo(), true);

  const redone = h.redo();
  assert.ok(redone);
  assert.equal(h.count(), 2);
  assert.equal(h.canRedo(), false);

  // 新規 push は redoStack をクリアする
  h.undo();
  assert.equal(h.canRedo(), true);
  h.push({ x: 0.2, y: 0.2, width: 0.1, height: 0.1 });
  assert.equal(h.canRedo(), false);
  assert.equal(h.count(), 2);

  assert.equal(h.clear(), true);
  assert.equal(h.count(), 0);
  assert.equal(h.canUndo(), false);
  assert.equal(h.canRedo(), false);
  assert.equal(h.clear(), false);
});

function createCheckerboardRgba(width, height) {
  const rgba = new Uint8ClampedArray(width * height * 4);
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const idx = (y * width + x) * 4;
      const val = ((x + y) % 2 === 0) ? 255 : 0;
      rgba[idx] = val;
      rgba[idx + 1] = val;
      rgba[idx + 2] = val;
      rgba[idx + 3] = 255;
    }
  }
  return rgba;
}

function createRecordingCanvasFactory(calls) {
  return function createMockCanvas(w, h) {
    const canvas = {
      width: w,
      height: h,
      _ctx: null,
      getContext() {
        if (!this._ctx) {
          const ctx = {
            canvas: this,
            imageSmoothingEnabled: true,
            clearRect(...args) {
              calls.push({ target: `${this.canvas.width}x${this.canvas.height}`, op: 'clearRect', args });
            },
            save() {
              calls.push({ target: `${this.canvas.width}x${this.canvas.height}`, op: 'save' });
            },
            restore() {
              calls.push({ target: `${this.canvas.width}x${this.canvas.height}`, op: 'restore' });
            },
            beginPath() {
              calls.push({ target: `${this.canvas.width}x${this.canvas.height}`, op: 'beginPath' });
            },
            rect(...args) {
              calls.push({ target: `${this.canvas.width}x${this.canvas.height}`, op: 'rect', args });
            },
            clip() {
              calls.push({ target: `${this.canvas.width}x${this.canvas.height}`, op: 'clip' });
            },
            drawImage(source, ...rest) {
              calls.push({
                target: `${this.canvas.width}x${this.canvas.height}`,
                op: 'drawImage',
                source,
                smoothing: this.imageSmoothingEnabled,
                argsCount: rest.length + 1,
                args: rest
              });
            }
          };
          this._ctx = ctx;
        }
        return this._ctx;
      }
    };
    return canvas;
  };
}

test('rectToPixelBox supports outward (default) and inward rounding and returns null for sub-1px inward rect', () => {
  const rect = { x: 0.101, y: 0.201, width: 0.201, height: 0.101 };
  // 100x100: rx*100 = 10.1, (rx+rw)*100 = 30.2, ry*100 = 20.1, (ry+rh)*100 = 30.2
  assert.deepEqual(blur.rectToPixelBox(rect, 100, 100), { sx: 10, sy: 20, sw: 21, sh: 11 });
  assert.deepEqual(blur.rectToPixelBox(rect, 100, 100, 'outward'), { sx: 10, sy: 20, sw: 21, sh: 11 });
  assert.deepEqual(blur.rectToPixelBox(rect, 100, 100, 'inward'), { sx: 11, sy: 21, sw: 19, sh: 9 });

  // 1px 未満の矩形は inward では null を返し、元画像を 1px も露出させない
  assert.equal(blur.rectToPixelBox({ x: 0.101, y: 0.201, width: 0.008, height: 0.2 }, 100, 100, 'inward'), null);
  assert.equal(blur.rectToPixelBox({ x: 0.101, y: 0.201, width: 0.2, height: 0.008 }, 100, 100, 'inward'), null);
  assert.throws(() => blur.rectToPixelBox(rect, 100, 100, 'nearest'), /Invalid rounding mode/);
});

test('rectToPixelBox clamps negative and out-of-bounds coordinates before rounding without shifting right/bottom edge', () => {
  // 負座標からはみ出す矩形は x+width を先に計算してから [0, 1] クランプし、右・下へずらさない
  assert.deepEqual(
    blur.rectToPixelBox({ x: -0.2, y: 0, width: 0.5, height: 0.5 }, 100, 100, 'inward'),
    { sx: 0, sy: 0, sw: 30, sh: 50 }
  );
  assert.deepEqual(
    blur.rectToPixelBox({ x: -0.25, y: -0.125, width: 0.5, height: 0.375 }, 100, 100, 'outward'),
    { sx: 0, sy: 0, sw: 25, sh: 25 }
  );

  // 完全画面外（左・上・右・下）および width/height <= 0・非有限値は null
  assert.equal(blur.rectToPixelBox({ x: -0.5, y: 0, width: 0.3, height: 0.5 }, 100, 100, 'inward'), null);
  assert.equal(blur.rectToPixelBox({ x: -0.5, y: 0, width: 0.3, height: 0.5 }, 100, 100, 'outward'), null);
  assert.equal(blur.rectToPixelBox({ x: 0, y: -0.5, width: 0.5, height: 0.5 }, 100, 100, 'inward'), null);
  assert.equal(blur.rectToPixelBox({ x: 1.1, y: 0, width: 0.3, height: 0.5 }, 100, 100, 'inward'), null);
  assert.equal(blur.rectToPixelBox({ x: 0, y: 1.0, width: 0.5, height: 0.2 }, 100, 100, 'outward'), null);
  assert.equal(blur.rectToPixelBox({ x: 0.2, y: 0.2, width: 0, height: 0.5 }, 100, 100, 'inward'), null);
  assert.equal(blur.rectToPixelBox({ x: 0.2, y: 0.2, width: -0.1, height: 0.5 }, 100, 100, 'inward'), null);
  assert.equal(blur.rectToPixelBox({ x: Infinity, y: 0, width: 0.5, height: 0.5 }, 100, 100, 'inward'), null);

  // composeImageData(reveal) でも完全画面外矩形で元画像が露出しないこと
  const width = 40;
  const height = 40;
  const src = createCheckerboardRgba(width, height);
  const fullBlurred = blur.composeImageData(src, width, height, [], { mode: blur.BLUR_MODES.REVEAL, blockSize: 20 });
  const offscreenReveal = blur.composeImageData(
    src,
    width,
    height,
    [{ x: -0.5, y: 0, width: 0.3, height: 0.5 }],
    { mode: blur.BLUR_MODES.REVEAL, blockSize: 20 }
  );
  assert.deepEqual(offscreenReveal, fullBlurred);
});

test('composeFinalCanvas rejects invalid mode without mutating targetCanvas and defaults omitted mode to hide', () => {
  const calls = [];
  const createCanvas = createRecordingCanvasFactory(calls);
  const targetCanvas = createCanvas(100, 100);
  const baseImage = { naturalWidth: 100, naturalHeight: 100 };

  const invalidModes = ['', ' ', 'HIDE', 'REVEAL', 'invert', 123, true, {}];
  for (const badMode of invalidModes) {
    assert.throws(
      () => blur.composeFinalCanvas(
        { baseImage, blurRects: [], mode: badMode },
        { createCanvas, targetCanvas }
      ),
      /Invalid blur mode/
    );
  }
  assert.equal(calls.length, 0, 'invalid mode must not touch targetCanvas');

  // mode 未指定・null は後方互換として hide 動作（矩形 0 個ならピクセル化なし）
  blur.composeFinalCanvas({ baseImage, blurRects: [] }, { createCanvas, targetCanvas });
  blur.composeFinalCanvas({ baseImage, blurRects: [], mode: null }, { createCanvas, targetCanvas });
  const drawCalls = calls.filter(c => c.op === 'drawImage');
  assert.equal(drawCalls.length, 2);
  assert.equal(drawCalls[0].source, baseImage);
  assert.equal(drawCalls[1].source, baseImage);
});

test('composeImageData in reveal mode with 0 rects pixelates entire image (Fail-Closed)', () => {
  const width = 80;
  const height = 80;
  const src = createCheckerboardRgba(width, height);
  const snapshot = new Uint8ClampedArray(src);

  const out = blur.composeImageData(src, width, height, [], { mode: blur.BLUR_MODES.REVEAL, blockSize: 20 });
  assert.deepEqual(src, snapshot, 'composeImageData must not mutate input buffer');

  let destroyedCount = 0;
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const idx = (y * width + x) * 4;
      assert.ok(out[idx] > 100 && out[idx] < 156, `pixel (${x},${y}) should be blurred, got ${out[idx]}`);
      if (out[idx] !== src[idx]) destroyedCount++;
    }
  }
  assert.equal(destroyedCount, width * height);

  // 不正 mode は例外を送出し入力を破壊しない
  assert.throws(
    () => blur.composeImageData(src, width, height, [], { mode: 'REVEAL' }),
    /Invalid blur mode/
  );
  assert.deepEqual(src, snapshot);
});

test('composeImageData in reveal mode reveals only inward boxes for overlapping fractional rects with zero outside leakage', () => {
  const width = 100;
  const height = 100;
  const src = createCheckerboardRgba(width, height);
  const rects = [
    { x: 0.103, y: 0.204, width: 0.305, height: 0.255 }, // inward: sx=11, sy=21, ex=40, ey=45 -> sw=29, sh=24
    { x: 0.302, y: 0.306, width: 0.304, height: 0.253 }, // inward: sx=31, sy=31, ex=60, ey=55 -> sw=29, sh=24
    { x: 0.701, y: 0.701, width: 0.005, height: 0.1 }    // sub-1px width -> inward null (ignored)
  ];

  const plan = blur.buildCompositionPlan(rects, width, height, blur.BLUR_MODES.REVEAL);
  assert.equal(plan.mode, blur.BLUR_MODES.REVEAL);
  assert.equal(plan.rounding, 'inward');
  assert.deepEqual(plan.boxes, [
    { sx: 11, sy: 21, sw: 29, sh: 24 },
    { sx: 31, sy: 31, sw: 29, sh: 24 }
  ]);

  const fullBlurred = blur.composeImageData(src, width, height, [], { mode: blur.BLUR_MODES.REVEAL, blockSize: 20 });
  const out = blur.composeImageData(src, width, height, rects, { mode: blur.BLUR_MODES.REVEAL, blockSize: 20 });

  function isInsideAnyBox(x, y) {
    return plan.boxes.some(b => x >= b.sx && x < b.sx + b.sw && y >= b.sy && y < b.sy + b.sh);
  }

  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const idx = (y * width + x) * 4;
      if (isInsideAnyBox(x, y)) {
        assert.equal(out[idx], src[idx], `revealed pixel (${x},${y}) must match original`);
        assert.equal(out[idx + 1], src[idx + 1]);
        assert.equal(out[idx + 2], src[idx + 2]);
        assert.equal(out[idx + 3], src[idx + 3]);
      } else {
        assert.equal(out[idx], fullBlurred[idx], `outside pixel (${x},${y}) must stay blurred (no leakage)`);
        assert.equal(out[idx + 1], fullBlurred[idx + 1]);
        assert.equal(out[idx + 2], fullBlurred[idx + 2]);
        assert.equal(out[idx + 3], fullBlurred[idx + 3]);
      }
    }
  }
});

test('composeFinalCanvas in reveal mode uses inward boxes for drawImage overwrite and executes overlayItems hook', () => {
  const calls = [];
  const createCanvas = createRecordingCanvasFactory(calls);
  const baseImage = { naturalWidth: 100, naturalHeight: 100 };
  const rects = [
    { x: 0.103, y: 0.204, width: 0.305, height: 0.255 }, // inward: 11, 21, 29, 24
    { x: 0.701, y: 0.701, width: 0.005, height: 0.1 }    // inward: null
  ];
  const overlayRendered = [];

  const out = blur.composeFinalCanvas(
    {
      baseImage,
      blurRects: rects,
      mode: blur.BLUR_MODES.REVEAL,
      overlayItems: [{ type: 'badge', text: 'ok' }]
    },
    {
      createCanvas,
      blockSize: 20,
      renderOverlayItem: (_ctx, item, w, h) => overlayRendered.push({ item, w, h })
    }
  );

  assert.equal(out.width, 100);
  assert.equal(out.height, 100);

  // 全面ボカシ用の一時キャンバス（100/20 = 5x5）が使われていること
  const fullDownscale = calls.find(c => c.target === '5x5' && c.op === 'drawImage');
  assert.ok(fullDownscale, 'reveal mode should pixelate full canvas first');
  assert.deepEqual(fullDownscale.args, [0, 0, 100, 100, 0, 0, 5, 5]);

  // baseImage からの上書き drawImage が inward ボックス (11, 21, 29, 24) と一致し smoothing=false であること
  const revealOverwriteCalls = calls.filter(
    c => c.target === '100x100' && c.op === 'drawImage' && c.source === baseImage && c.argsCount === 9
  );
  assert.equal(revealOverwriteCalls.length, 1);
  assert.equal(revealOverwriteCalls[0].smoothing, false);
  assert.deepEqual(revealOverwriteCalls[0].args, [11, 21, 29, 24, 11, 21, 29, 24]);

  // overlayItems フックが reveal モードでも実行されること
  assert.equal(overlayRendered.length, 1);
  assert.equal(overlayRendered[0].item.type, 'badge');
});

test('composeFinalCanvas in reveal mode clips to inward box when output dimensions differ from baseImage natural size', () => {
  const calls = [];
  const createCanvas = createRecordingCanvasFactory(calls);
  const baseImage = { naturalWidth: 200, naturalHeight: 200 };
  const rects = [{ x: 0.103, y: 0.204, width: 0.305, height: 0.255 }]; // 100x100 inward: 11, 21, 29, 24

  blur.composeFinalCanvas(
    {
      baseImage,
      blurRects: rects,
      mode: blur.BLUR_MODES.REVEAL
    },
    {
      createCanvas,
      width: 100,
      height: 100,
      blockSize: 20
    }
  );

  const targetCalls = calls.filter(c => c.target === '100x100');
  const beginIdx = targetCalls.findIndex(c => c.op === 'beginPath');
  assert.ok(beginIdx > 0, 'scaled reveal mode should call save before beginPath');

  const clipSequence = targetCalls.slice(beginIdx - 1, beginIdx + 5);
  assert.deepEqual(
    clipSequence.map(c => c.op),
    ['save', 'beginPath', 'rect', 'clip', 'drawImage', 'restore']
  );
  assert.deepEqual(clipSequence[2].args, [11, 21, 29, 24]);
  assert.equal(clipSequence[4].source, baseImage);
  assert.deepEqual(clipSequence[4].args, [0, 0, 100, 100]);
});

test('composeFinalCanvas in reveal mode with 0 rects pixelates full canvas with zero baseImage overwrite calls', () => {
  const calls = [];
  const createCanvas = createRecordingCanvasFactory(calls);
  const baseImage = { naturalWidth: 100, naturalHeight: 100 };

  blur.composeFinalCanvas(
    {
      baseImage,
      blurRects: [],
      mode: blur.BLUR_MODES.REVEAL
    },
    {
      createCanvas,
      blockSize: 20
    }
  );

  const fullDownscale = calls.find(c => c.target === '5x5' && c.op === 'drawImage');
  assert.ok(fullDownscale, '0-rect reveal mode should still pixelate full canvas');
  const revealOverwrites = calls.filter(
    c => c.target === '100x100' && c.op === 'drawImage' && c.source === baseImage && c.argsCount === 9
  );
  assert.equal(revealOverwrites.length, 0);
});

/* ============================================================================
 * Issue #125: 3 方式（mosaic / blur / solid）の検証テスト
 * ============================================================================ */

function createFullRecordingCanvasFactory(calls, options) {
  const opts = options || {};
  return function createMockCanvas(w, h) {
    const canvas = {
      width: w,
      height: h,
      _ctx: null,
      getContext() {
        if (!this._ctx) {
          const ctx = {
            canvas: this,
            imageSmoothingEnabled: true,
            globalAlpha: opts.initialGlobalAlpha !== undefined ? opts.initialGlobalAlpha : 1,
            globalCompositeOperation: opts.initialCompositeOp || 'source-over',
            fillStyle: '#000000',
            set filter(val) {
              throw new Error(`ctx.filter must not be used (attempted: ${String(val)})`);
            },
            get filter() {
              return 'none';
            },
            clearRect(...args) {
              calls.push({ target: `${this.canvas.width}x${this.canvas.height}`, op: 'clearRect', args });
            },
            save() {
              calls.push({ target: `${this.canvas.width}x${this.canvas.height}`, op: 'save' });
            },
            restore() {
              calls.push({ target: `${this.canvas.width}x${this.canvas.height}`, op: 'restore' });
            },
            beginPath() {
              calls.push({ target: `${this.canvas.width}x${this.canvas.height}`, op: 'beginPath' });
            },
            rect(...args) {
              calls.push({ target: `${this.canvas.width}x${this.canvas.height}`, op: 'rect', args });
            },
            clip() {
              calls.push({ target: `${this.canvas.width}x${this.canvas.height}`, op: 'clip' });
            },
            fillRect(...args) {
              calls.push({
                target: `${this.canvas.width}x${this.canvas.height}`,
                op: 'fillRect',
                args,
                fillStyle: this.fillStyle,
                globalAlpha: this.globalAlpha,
                globalCompositeOperation: this.globalCompositeOperation
              });
            },
            drawImage(source, ...rest) {
              calls.push({
                target: `${this.canvas.width}x${this.canvas.height}`,
                op: 'drawImage',
                source,
                smoothing: this.imageSmoothingEnabled,
                globalAlpha: this.globalAlpha,
                globalCompositeOperation: this.globalCompositeOperation,
                argsCount: rest.length + 1,
                args: rest
              });
            },
            getImageData(sx, sy, sw, sh) {
              calls.push({ target: `${this.canvas.width}x${this.canvas.height}`, op: 'getImageData', args: [sx, sy, sw, sh] });
              if (opts.throwOnGetImageData) {
                throw new Error('SecurityError: tainted canvas');
              }
              const data = new Uint8ClampedArray(sw * sh * 4);
              for (let i = 0; i < data.length; i += 4) {
                data[i] = 100;
                data[i + 1] = 150;
                data[i + 2] = 200;
                data[i + 3] = 255;
              }
              return { width: sw, height: sh, data };
            },
            createImageData(sw, sh) {
              calls.push({ target: `${this.canvas.width}x${this.canvas.height}`, op: 'createImageData', args: [sw, sh] });
              return { width: sw, height: sh, data: new Uint8ClampedArray(sw * sh * 4) };
            },
            putImageData(imageData, dx, dy) {
              calls.push({
                target: `${this.canvas.width}x${this.canvas.height}`,
                op: 'putImageData',
                args: [dx, dy],
                width: imageData.width,
                height: imageData.height
              });
              if (opts.throwOnPutImageData) {
                throw new Error('putImageData failed');
              }
            }
          };
          this._ctx = ctx;
        }
        return this._ctx;
      }
    };
    return canvas;
  };
}

function createTextStrokeRgba(width, height) {
  const rgba = new Uint8ClampedArray(width * height * 4);
  // 白背景に文字ストローク相当の 2px 黒縦横線・グリフ風パターンを描画
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const idx = (y * width + x) * 4;
      const cellX = x % 12;
      const cellY = y % 18;
      const isStroke =
        (cellX >= 2 && cellX <= 3 && cellY >= 2 && cellY <= 14) ||
        (cellY >= 2 && cellY <= 3 && cellX >= 2 && cellX <= 9) ||
        (cellY >= 8 && cellY <= 9 && cellX >= 2 && cellX <= 8);
      const val = isStroke ? 0 : 255;
      rgba[idx] = val;
      rgba[idx + 1] = val;
      rgba[idx + 2] = val;
      rgba[idx + 3] = 255;
    }
  }
  return rgba;
}

function computeRegionStdDev(rgba, width, box) {
  let sum = 0;
  let count = 0;
  for (let y = box.sy; y < box.sy + box.sh; y++) {
    for (let x = box.sx; x < box.sx + box.sw; x++) {
      const idx = (y * width + x) * 4;
      sum += rgba[idx];
      count++;
    }
  }
  const mean = sum / count;
  let sq = 0;
  for (let y = box.sy; y < box.sy + box.sh; y++) {
    for (let x = box.sx; x < box.sx + box.sw; x++) {
      const idx = (y * width + x) * 4;
      const d = rgba[idx] - mean;
      sq += d * d;
    }
  }
  return Math.sqrt(sq / count);
}

test('resolveBlurStyle defaults undefined/null to mosaic and rejects invalid styles (Fail-Closed)', () => {
  assert.equal(blur.resolveBlurStyle(undefined), blur.BLUR_STYLES.MOSAIC);
  assert.equal(blur.resolveBlurStyle(null), blur.BLUR_STYLES.MOSAIC);
  assert.equal(blur.resolveBlurStyle('mosaic'), 'mosaic');
  assert.equal(blur.resolveBlurStyle('blur'), 'blur');
  assert.equal(blur.resolveBlurStyle('solid'), 'solid');

  const invalidStyles = ['', ' ', 'MOSAIC', 'BLUR', 'SOLID', 'gaussian', 123, true, {}];
  for (const badStyle of invalidStyles) {
    assert.throws(() => blur.resolveBlurStyle(badStyle), /Invalid blur style/);
  }
});

test('composeFinalCanvas and composeImageData reject invalid styles without mutating targetCanvas or input rgba', () => {
  const calls = [];
  const createCanvas = createFullRecordingCanvasFactory(calls);
  const targetCanvas = createCanvas(100, 100);
  const baseImage = { naturalWidth: 100, naturalHeight: 100 };
  const src = createCheckerboardRgba(40, 40);
  const snapshot = new Uint8ClampedArray(src);

  const invalidStyles = ['', ' ', 'MOSAIC', 'BLUR', 'SOLID', 'gaussian', 123, true, {}];
  for (const badStyle of invalidStyles) {
    assert.throws(
      () => blur.composeFinalCanvas(
        { baseImage, blurRects: [{ x: 0.1, y: 0.1, width: 0.5, height: 0.5 }], mode: blur.BLUR_MODES.HIDE, style: badStyle },
        { createCanvas, targetCanvas }
      ),
      /Invalid blur style/
    );
    assert.throws(
      () => blur.composeImageData(src, 40, 40, [{ x: 0.1, y: 0.1, width: 0.5, height: 0.5 }], {
        mode: blur.BLUR_MODES.HIDE,
        style: badStyle
      }),
      /Invalid blur style/
    );
  }
  assert.equal(calls.length, 0, 'invalid style must not touch targetCanvas');
  assert.deepEqual(src, snapshot, 'invalid style must not mutate input rgba');

  // style 省略・null は後方互換として mosaic 動作になる
  const planOmitted = blur.buildCompositionPlan([], 100, 100, blur.BLUR_MODES.HIDE);
  const planNull = blur.buildCompositionPlan([], 100, 100, blur.BLUR_MODES.REVEAL, null);
  assert.equal(planOmitted.style, blur.BLUR_STYLES.MOSAIC);
  assert.equal(planNull.style, blur.BLUR_STYLES.MOSAIC);

  const mosaicExplicit = blur.composeImageData(src, 40, 40, [], { mode: blur.BLUR_MODES.REVEAL, style: 'mosaic', blockSize: 20 });
  const mosaicOmitted = blur.composeImageData(src, 40, 40, [], { mode: blur.BLUR_MODES.REVEAL, blockSize: 20 });
  const mosaicNull = blur.composeImageData(src, 40, 40, [], { mode: blur.BLUR_MODES.REVEAL, style: null, blockSize: 20 });
  assert.deepEqual(mosaicOmitted, mosaicExplicit);
  assert.deepEqual(mosaicNull, mosaicExplicit);
});

test('blur style irreversibly destroys checkerboard and text-stroke patterns, preserves alpha=255, and guards weak blockSize', () => {
  // 1. 1px 市松模様: マスク領域内が中間値付近へ収束しコントラスト消失
  const cw = 120;
  const ch = 120;
  const checker = createCheckerboardRgba(cw, ch);
  const rect = { x: 0.2, y: 0.2, width: 0.6, height: 0.6 }; // box: 24..96 (72x72)
  const blurredChecker = blur.composeImageData(checker, cw, ch, [rect], {
    mode: blur.BLUR_MODES.HIDE,
    style: blur.BLUR_STYLES.BLUR,
    blockSize: 20
  });
  for (let y = 24; y < 96; y++) {
    for (let x = 24; x < 96; x++) {
      const idx = (y * cw + x) * 4;
      assert.ok(blurredChecker[idx] > 100 && blurredChecker[idx] < 156, `checker (${x},${y}) got ${blurredChecker[idx]}`);
      assert.equal(blurredChecker[idx + 3], 255);
    }
  }

  // 2. 文字ストローク相当パターン: 標準偏差が元値の 25% 以下、アルファ 255 維持
  const tw = 160;
  const th = 160;
  const textImg = createTextStrokeRgba(tw, th);
  const textBox = { sx: 20, sy: 20, sw: 120, sh: 120 };
  const origStdDev = computeRegionStdDev(textImg, tw, textBox);
  assert.ok(origStdDev > 50, `original text pattern should have high contrast, got stdDev=${origStdDev}`);

  const blurredText = blur.composeImageData(
    textImg,
    tw,
    th,
    [{ x: 20 / tw, y: 20 / th, width: 120 / tw, height: 120 / th }],
    { mode: blur.BLUR_MODES.HIDE, style: blur.BLUR_STYLES.BLUR }
  );
  const blurredStdDev = computeRegionStdDev(blurredText, tw, textBox);
  assert.ok(
    blurredStdDev <= origStdDev * 0.25,
    `blurred stdDev (${blurredStdDev.toFixed(2)}) must be <= 25% of original (${(origStdDev * 0.25).toFixed(2)})`
  );
  for (let y = textBox.sy; y < textBox.sy + textBox.sh; y++) {
    for (let x = textBox.sx; x < textBox.sx + textBox.sw; x++) {
      assert.equal(blurredText[(y * tw + x) * 4 + 3], 255);
    }
  }

  // 3. blockSize 弱設定ガード（下限 20 未満は computeBlockSize へフォールバック）
  const defaultBlur = blur.composeImageData(textImg, tw, th, [rect], {
    mode: blur.BLUR_MODES.HIDE,
    style: blur.BLUR_STYLES.BLUR
  });
  for (const weakSize of [1, 5, 19, 0, -10, NaN, Infinity]) {
    const guarded = blur.composeImageData(textImg, tw, th, [rect], {
      mode: blur.BLUR_MODES.HIDE,
      style: blur.BLUR_STYLES.BLUR,
      blockSize: weakSize
    });
    assert.deepEqual(guarded, defaultBlur, `weak blockSize=${weakSize} must fall back to safe default`);
  }
});

test('solid style fills masked region with opaque DEFAULT_SOLID_COLOR and enforces globalAlpha=1 / source-over on canvas', () => {
  // ImageData 経路: 半透明入力に対しても完全不透明 (alpha=255) の #0f172a (15, 23, 42) で塗りつぶす
  const w = 80;
  const h = 80;
  const src = createCheckerboardRgba(w, h);
  for (let i = 3; i < src.length; i += 4) {
    src[i] = 128;
  }
  const rect = { x: 0.25, y: 0.25, width: 0.5, height: 0.5 }; // 20..60
  const out = blur.composeImageData(src, w, h, [rect], {
    mode: blur.BLUR_MODES.HIDE,
    style: blur.BLUR_STYLES.SOLID
  });
  assert.equal(blur.DEFAULT_SOLID_COLOR, '#0f172a');
  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w; x++) {
      const idx = (y * w + x) * 4;
      if (x >= 20 && x < 60 && y >= 20 && y < 60) {
        assert.equal(out[idx], 15);
        assert.equal(out[idx + 1], 23);
        assert.equal(out[idx + 2], 42);
        assert.equal(out[idx + 3], 255);
      } else {
        assert.equal(out[idx], src[idx]);
        assert.equal(out[idx + 3], 128);
      }
    }
  }

  // Canvas 経路: 既存 ctx が半透明・別合成モードでも globalAlpha=1 / source-over を強制して fillRect
  const calls = [];
  const createCanvas = createFullRecordingCanvasFactory(calls, {
    initialGlobalAlpha: 0.2,
    initialCompositeOp: 'multiply'
  });
  const baseImage = { naturalWidth: 100, naturalHeight: 100 };

  blur.composeFinalCanvas(
    { baseImage, blurRects: [rect], mode: blur.BLUR_MODES.HIDE, style: blur.BLUR_STYLES.SOLID },
    { createCanvas }
  );
  const fillCall = calls.find(c => c.target === '100x100' && c.op === 'fillRect');
  assert.ok(fillCall, 'solid style must call fillRect');
  assert.deepEqual(fillCall.args, [25, 25, 50, 50]);
  assert.equal(fillCall.fillStyle, '#0f172a');
  assert.equal(fillCall.globalAlpha, 1);
  assert.equal(fillCall.globalCompositeOperation, 'source-over');

  // reveal × solid (0 rects): baseImage を全面へ一度も描かず単色全面塗りつぶしのみ実行
  const revealCalls = [];
  const createRevealCanvas = createFullRecordingCanvasFactory(revealCalls);
  blur.composeFinalCanvas(
    { baseImage, blurRects: [], mode: blur.BLUR_MODES.REVEAL, style: blur.BLUR_STYLES.SOLID },
    { createCanvas: createRevealCanvas }
  );
  const baseDraws = revealCalls.filter(c => c.op === 'drawImage' && c.source === baseImage);
  assert.equal(baseDraws.length, 0, 'reveal × solid with 0 rects must never draw baseImage');
  const fullFill = revealCalls.find(c => c.op === 'fillRect');
  assert.ok(fullFill);
  assert.deepEqual(fullFill.args, [0, 0, 100, 100]);

  // 不正な solidColor（半透明など）は Fail-Closed で拒否
  assert.throws(
    () => blur.composeImageData(src, w, h, [rect], {
      mode: blur.BLUR_MODES.HIDE,
      style: blur.BLUR_STYLES.SOLID,
      solidColor: 'rgba(0,0,0,0.5)'
    }),
    /Invalid solid color/
  );
});

test('all 3 styles have zero boundary leakage in hide and reveal modes and fail-closed on reveal 0 rects', () => {
  const width = 100;
  const height = 100;
  const src = createCheckerboardRgba(width, height);
  const rects = [
    { x: 0.103, y: 0.204, width: 0.305, height: 0.255 },
    { x: 0.302, y: 0.306, width: 0.304, height: 0.253 },
    { x: 0.701, y: 0.701, width: 0.005, height: 0.1 }
  ];

  const allStyles = [blur.BLUR_STYLES.MOSAIC, blur.BLUR_STYLES.BLUR, blur.BLUR_STYLES.SOLID];

  for (const style of allStyles) {
    // 1. hide モード: outward ボックス外は無改変
    const hidePlan = blur.buildCompositionPlan(rects, width, height, blur.BLUR_MODES.HIDE, style);
    const hideOut = blur.composeImageData(src, width, height, rects, {
      mode: blur.BLUR_MODES.HIDE,
      style,
      blockSize: 20
    });
    const inHideBox = (x, y) => hidePlan.boxes.some(b => x >= b.sx && x < b.sx + b.sw && y >= b.sy && y < b.sy + b.sh);
    for (let y = 0; y < height; y++) {
      for (let x = 0; x < width; x++) {
        if (inHideBox(x, y)) continue;
        const idx = (y * width + x) * 4;
        assert.equal(hideOut[idx], src[idx], `hide ${style}: outside (${x},${y}) must remain untouched`);
        assert.equal(hideOut[idx + 1], src[idx + 1]);
        assert.equal(hideOut[idx + 2], src[idx + 2]);
        assert.equal(hideOut[idx + 3], src[idx + 3]);
      }
    }

    // 2. reveal モード × 0 個: 全方式で全面マスク（Fail-Closed）
    const fullMasked = blur.composeImageData(src, width, height, [], {
      mode: blur.BLUR_MODES.REVEAL,
      style,
      blockSize: 20
    });
    let changedPixels = 0;
    for (let y = 0; y < height; y++) {
      for (let x = 0; x < width; x++) {
        const idx = (y * width + x) * 4;
        if (fullMasked[idx] !== src[idx]) changedPixels++;
      }
    }
    assert.equal(changedPixels, width * height, `reveal 0-rect ${style} must mask entire image`);

    // 3. reveal モード × 複数矩形: inward ボックス内は元画像完全一致、外側は 0-rect 全面マスク完全一致
    const revealPlan = blur.buildCompositionPlan(rects, width, height, blur.BLUR_MODES.REVEAL, style);
    const revealOut = blur.composeImageData(src, width, height, rects, {
      mode: blur.BLUR_MODES.REVEAL,
      style,
      blockSize: 20
    });
    const inRevealBox = (x, y) => revealPlan.boxes.some(b => x >= b.sx && x < b.sx + b.sw && y >= b.sy && y < b.sy + b.sh);
    for (let y = 0; y < height; y++) {
      for (let x = 0; x < width; x++) {
        const idx = (y * width + x) * 4;
        if (inRevealBox(x, y)) {
          assert.equal(revealOut[idx], src[idx], `reveal ${style}: inside (${x},${y}) must match original`);
          assert.equal(revealOut[idx + 1], src[idx + 1]);
          assert.equal(revealOut[idx + 2], src[idx + 2]);
          assert.equal(revealOut[idx + 3], src[idx + 3]);
        } else {
          assert.equal(revealOut[idx], fullMasked[idx], `reveal ${style}: outside (${x},${y}) must match fullMasked`);
          assert.equal(revealOut[idx + 1], fullMasked[idx + 1]);
          assert.equal(revealOut[idx + 2], fullMasked[idx + 2]);
          assert.equal(revealOut[idx + 3], fullMasked[idx + 3]);
        }
      }
    }
  }
});

test('composeFinalCanvas never uses ctx.filter across all 3 styles × 2 modes, uses clip() + smoothing=true for blur, and fails closed on getImageData/putImageData errors', () => {
  const baseImage = { naturalWidth: 1920, naturalHeight: 1080 };
  const rects = [{ x: 0.1, y: 0.2, width: 0.2, height: 0.2 }]; // 384x216, blockSize=27 -> small 14x8, padded 16x10

  // 全 3 方式 × 2 モードで ctx.filter setter トラップに引っかからないこと
  for (const style of [blur.BLUR_STYLES.MOSAIC, blur.BLUR_STYLES.BLUR, blur.BLUR_STYLES.SOLID]) {
    for (const mode of [blur.BLUR_MODES.HIDE, blur.BLUR_MODES.REVEAL]) {
      const calls = [];
      const createCanvas = createFullRecordingCanvasFactory(calls);
      blur.composeFinalCanvas({ baseImage, blurRects: rects, mode, style }, { createCanvas });
      assert.ok(calls.length > 0);
    }
  }

  // blur 経路の Canvas 詳細検証: 段階的縮小 -> getImageData -> 1px パディング putImageData -> clip() + smoothing=true 拡大
  const blurCalls = [];
  const createBlurCanvas = createFullRecordingCanvasFactory(blurCalls);
  blur.composeFinalCanvas(
    { baseImage, blurRects: rects, mode: blur.BLUR_MODES.HIDE, style: blur.BLUR_STYLES.BLUR },
    { createCanvas: createBlurCanvas }
  );

  const getImgCall = blurCalls.find(c => c.target === '14x8' && c.op === 'getImageData');
  assert.ok(getImgCall, 'blur must call getImageData on 14x8 small canvas');

  const putImgCall = blurCalls.find(c => c.target === '16x10' && c.op === 'putImageData');
  assert.ok(putImgCall, 'blur must call putImageData on 1px-padded 16x10 canvas');

  const mainCalls = blurCalls.filter(c => c.target === '1920x1080');
  const clipIdx = mainCalls.findIndex(c => c.op === 'clip');
  assert.ok(clipIdx > 0, 'blur upscale must call clip() on target canvas');
  const upscaleDraw = mainCalls[clipIdx + 1];
  assert.equal(upscaleDraw.op, 'drawImage');
  assert.equal(upscaleDraw.smoothing, true);
  assert.deepEqual(upscaleDraw.args, [1, 1, 14, 8, 192, 216, 385, 216]);

  // getImageData / putImageData 失敗時は無音フォールバックせず例外送出（Fail-Closed）
  const failGetFactory = createFullRecordingCanvasFactory([], { throwOnGetImageData: true });
  assert.throws(
    () => blur.composeFinalCanvas(
      { baseImage, blurRects: rects, mode: blur.BLUR_MODES.HIDE, style: blur.BLUR_STYLES.BLUR },
      { createCanvas: failGetFactory }
    ),
    /SecurityError/
  );
  const failPutFactory = createFullRecordingCanvasFactory([], { throwOnPutImageData: true });
  assert.throws(
    () => blur.composeFinalCanvas(
      { baseImage, blurRects: rects, mode: blur.BLUR_MODES.HIDE, style: blur.BLUR_STYLES.BLUR },
      { createCanvas: failPutFactory }
    ),
    /putImageData failed/
  );
});

test('composeFinalCanvas resets dirty globalAlpha and globalCompositeOperation on reused targetCanvas across all 3 styles and 2 modes', () => {
  const baseImage = { naturalWidth: 100, naturalHeight: 100 };
  const rects = [{ x: 0.2, y: 0.2, width: 0.4, height: 0.4 }];

  for (const style of [blur.BLUR_STYLES.MOSAIC, blur.BLUR_STYLES.BLUR, blur.BLUR_STYLES.SOLID]) {
    for (const mode of [blur.BLUR_MODES.HIDE, blur.BLUR_MODES.REVEAL]) {
      const calls = [];
      const createCanvas = createFullRecordingCanvasFactory(calls);
      const targetCanvas = createCanvas(100, 100);
      const targetCtx = targetCanvas.getContext('2d');
      targetCtx.globalAlpha = 0.25;
      targetCtx.globalCompositeOperation = 'multiply';

      blur.composeFinalCanvas(
        { baseImage, blurRects: rects, mode, style },
        { createCanvas, targetCanvas, blockSize: 20 }
      );

      const paintOps = calls.filter(
        c => c.target === '100x100' && (c.op === 'drawImage' || c.op === 'fillRect')
      );
      assert.ok(paintOps.length > 0, `${style}/${mode} must perform at least one paint operation on targetCanvas`);
      for (const op of paintOps) {
        assert.equal(op.globalAlpha, 1, `${style}/${mode} ${op.op} must run with globalAlpha=1`);
        assert.equal(op.globalCompositeOperation, 'source-over', `${style}/${mode} ${op.op} must run with source-over`);
      }
    }
  }
});

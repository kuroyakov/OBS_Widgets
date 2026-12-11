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

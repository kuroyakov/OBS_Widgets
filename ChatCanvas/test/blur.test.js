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

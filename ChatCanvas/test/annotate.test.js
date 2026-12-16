'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const annotate = require('../js/annotate.js');

test('parseInitialPadMode defaults to share and only activates annotate on ?mode=annotate', () => {
  assert.equal(annotate.parseInitialPadMode(''), 'share');
  assert.equal(annotate.parseInitialPadMode('?mode=share'), 'share');
  assert.equal(annotate.parseInitialPadMode('?mode=unknown'), 'share');
  assert.equal(annotate.parseInitialPadMode('?foo=bar'), 'share');
  assert.equal(annotate.parseInitialPadMode(null), 'share');
  assert.equal(annotate.parseInitialPadMode('?mode=annotate'), 'annotate');
  assert.equal(annotate.parseInitialPadMode('?foo=1&mode=ANNOTATE'), 'annotate');
  assert.equal(annotate.parseInitialPadMode('mode=annotate'), 'annotate');
});

test('buildDrawLinePayload strips unknown fields, clamps coordinates, and rejects non-finite inputs', () => {
  const ok = annotate.buildDrawLinePayload(-0.2, 0.5, 1.5, 0.75, '#06B6D4', 14);
  assert.deepEqual(ok, {
    type: 'draw_line',
    x1: 0,
    y1: 0.5,
    x2: 1,
    y2: 0.75,
    color: '#06b6d4',
    width: 14
  });
  assert.deepEqual(Object.keys(ok).sort(), ['color', 'type', 'width', 'x1', 'x2', 'y1', 'y2']);

  assert.equal(annotate.buildDrawLinePayload(NaN, 0.5, 0.6, 0.7, '#ef4444', 8), null);
  assert.equal(annotate.buildDrawLinePayload(0.1, Infinity, 0.6, 0.7, '#ef4444', 8), null);

  // 不正な色・太さは安全なデフォルトへフォールバック
  const fallback = annotate.buildDrawLinePayload(0.1, 0.2, 0.3, 0.4, 'javascript:alert(1)', -99);
  assert.equal(fallback.color, '#ef4444');
  assert.equal(fallback.width, 8);
});

test('buildSyncHistoryPayload strictly strips imageData, sourceName, ocrText, and px coordinates (REQ-01 / A2)', () => {
  const maliciousHistory = [
    {
      type: 'pen',
      color: '#facc15',
      width: 8,
      imageData: 'data:image/jpeg;base64,/9j/SECRET_RAW_CAPTURE',
      sourceName: 'Private Browser Window',
      ocrText: 'SECRET_OCR_TEXT',
      points: [
        { normX: 0.1, normY: 0.2, pxX: 192, pxY: 216, leaked: 'nope' },
        { normX: 1.5, normY: -0.3, pxX: 2880, pxY: -324 }
      ]
    },
    {
      type: 'arrow',
      color: '#ffffff',
      width: 14,
      x1: 0.2,
      y1: 0.3,
      x2: 0.8,
      y2: 0.9,
      imageData: 'data:image/png;base64,SECRET',
      sourceName: 'Desktop'
    },
    {
      type: 'unknown_tool',
      x1: 0.1,
      y1: 0.1,
      x2: 0.2,
      y2: 0.2
    },
    {
      type: 'pen',
      color: '#ef4444',
      width: 4,
      points: [{ normX: 0.5, normY: 0.5 }] // 1点のみは描画不可のため除外
    }
  ];

  const payload = annotate.buildSyncHistoryPayload(maliciousHistory);
  assert.equal(payload.type, 'sync_history');
  assert.deepEqual(Object.keys(payload).sort(), ['history', 'type']);
  assert.equal(payload.history.length, 2);

  const pen = payload.history[0];
  assert.deepEqual(Object.keys(pen).sort(), ['color', 'points', 'type', 'width']);
  assert.deepEqual(pen.points, [
    { normX: 0.1, normY: 0.2 },
    { normX: 1, normY: 0 }
  ]);
  assert.equal('imageData' in pen, false);
  assert.equal('sourceName' in pen, false);
  assert.equal('ocrText' in pen, false);

  const arrow = payload.history[1];
  assert.deepEqual(Object.keys(arrow).sort(), ['color', 'type', 'width', 'x1', 'x2', 'y1', 'y2']);
  assert.equal('imageData' in arrow, false);
  assert.equal('sourceName' in arrow, false);

  const serialized = JSON.stringify(payload);
  assert.equal(serialized.includes('SECRET_RAW_CAPTURE'), false);
  assert.equal(serialized.includes('Private Browser Window'), false);
  assert.equal(serialized.includes('SECRET_OCR_TEXT'), false);
});

test('validateCustomEventPayload unwraps eventData and blocks unknown event types', () => {
  const clearEv = annotate.validateCustomEventPayload({ eventData: { type: 'clear', extra: 'drop' } });
  assert.deepEqual(clearEv, { type: 'clear' });

  const lineEv = annotate.validateCustomEventPayload({
    eventData: { type: 'draw_line', x1: 0.1, y1: 0.2, x2: 0.3, y2: 0.4, color: '#ef4444', width: 4, secret: 'x' }
  });
  assert.deepEqual(lineEv, {
    type: 'draw_line',
    x1: 0.1,
    y1: 0.2,
    x2: 0.3,
    y2: 0.4,
    color: '#ef4444',
    width: 4
  });

  assert.equal(annotate.validateCustomEventPayload({ type: 'raw_capture', imageData: 'abc' }), null);
  assert.equal(annotate.validateCustomEventPayload(null), null);
});

test('computeStageLayout and clientToNormalizedStage guard against 0px and non-finite inputs (ERR-05)', () => {
  assert.deepEqual(annotate.computeStageLayout(1920, 1080), { width: 1920, height: 1080 });
  assert.deepEqual(annotate.computeStageLayout(1000, 1000), { width: 1000, height: 562 });
  assert.deepEqual(annotate.computeStageLayout(1600, 450), { width: 800, height: 450 });
  assert.deepEqual(annotate.computeStageLayout(0, 0), { width: 1, height: 1 });
  assert.deepEqual(annotate.computeStageLayout(NaN, 500), { width: 1, height: 1 });

  assert.equal(annotate.clientToNormalizedStage(100, 100, { left: 0, top: 0, width: 0, height: 100 }), null);
  assert.equal(annotate.clientToNormalizedStage(100, 100, { left: 0, top: 0, width: 100, height: 0 }), null);
  assert.equal(annotate.clientToNormalizedStage(NaN, 100, { left: 0, top: 0, width: 100, height: 100 }), null);

  const pt = annotate.clientToNormalizedStage(150, 75, { left: 50, top: 25, width: 200, height: 100 }, 1920, 1080);
  assert.deepEqual(pt, { normX: 0.5, normY: 0.5, pxX: 960, pxY: 540 });
});

test('shouldRunAnnotateAutoSync only returns true when all safety conditions hold (REQ-07 / A7)', () => {
  const base = {
    padMode: 'annotate',
    liveActive: false,
    isAutoSyncEnabled: true,
    documentHidden: false,
    isDrawing: false,
    historyCount: 0,
    isConnected: true,
    hasSource: true,
    isFetchingScreenshot: false
  };
  assert.equal(annotate.shouldRunAnnotateAutoSync(base), true);
  assert.equal(annotate.shouldRunAnnotateAutoSync({ ...base, padMode: 'share' }), false);
  assert.equal(annotate.shouldRunAnnotateAutoSync({ ...base, liveActive: true }), false);
  assert.equal(annotate.shouldRunAnnotateAutoSync({ ...base, isAutoSyncEnabled: false }), false);
  assert.equal(annotate.shouldRunAnnotateAutoSync({ ...base, documentHidden: true }), false);
  assert.equal(annotate.shouldRunAnnotateAutoSync({ ...base, isDrawing: true }), false);
  assert.equal(annotate.shouldRunAnnotateAutoSync({ ...base, historyCount: 1 }), false);
  assert.equal(annotate.shouldRunAnnotateAutoSync({ ...base, isConnected: false }), false);
  assert.equal(annotate.shouldRunAnnotateAutoSync({ ...base, hasSource: false }), false);
  assert.equal(annotate.shouldRunAnnotateAutoSync({ ...base, isFetchingScreenshot: true }), false);
});

test('createAnnotateHistory manages Undo/Redo/Clear independently and returns defensive copies', () => {
  const hist = annotate.createAnnotateHistory();
  assert.equal(hist.count(), 0);
  assert.equal(hist.canUndo(), false);
  assert.equal(hist.canRedo(), false);

  assert.equal(hist.push({ type: 'rect', color: '#ef4444', width: 8, x1: 0.1, y1: 0.1, x2: 0.5, y2: 0.5, extra: 'drop' }), true);
  assert.equal(hist.push({ type: 'ellipse', color: '#06b6d4', width: 4, x1: 0.2, y1: 0.2, x2: 0.6, y2: 0.6 }), true);
  assert.equal(hist.count(), 2);
  assert.equal(hist.canUndo(), true);

  // 防御コピー検証
  const snapshot = hist.getItems();
  snapshot[0].x1 = 0.99;
  assert.equal(hist.getItems()[0].x1, 0.1);
  assert.equal('extra' in hist.getItems()[0], false);

  assert.equal(hist.undo(), true);
  assert.equal(hist.count(), 1);
  assert.equal(hist.canRedo(), true);

  assert.equal(hist.redo(), true);
  assert.equal(hist.count(), 2);
  assert.equal(hist.canRedo(), false);

  assert.equal(hist.clear(), true);
  assert.equal(hist.count(), 0);
  assert.equal(hist.clear(), false);
});

test('applyCustomEventToCanvas dispatches draw_line, sync_history, and clear safely', () => {
  const ops = [];
  const ctx = {
    save() { ops.push('save'); },
    restore() { ops.push('restore'); },
    beginPath() { ops.push('beginPath'); },
    closePath() { ops.push('closePath'); },
    moveTo(x, y) { ops.push(['moveTo', x, y]); },
    lineTo(x, y) { ops.push(['lineTo', x, y]); },
    stroke() { ops.push('stroke'); },
    fill() { ops.push('fill'); },
    strokeRect(x, y, w, h) { ops.push(['strokeRect', x, y, w, h]); },
    ellipse(cx, cy, rx, ry) { ops.push(['ellipse', cx, cy, rx, ry]); },
    clearRect(x, y, w, h) { ops.push(['clearRect', x, y, w, h]); }
  };

  assert.equal(annotate.applyCustomEventToCanvas(ctx, 1920, 1080, {
    eventData: { type: 'draw_line', x1: 0.5, y1: 0.5, x2: 1.0, y2: 1.0, color: '#ef4444', width: 8 }
  }), true);
  assert.ok(ops.some((op) => Array.isArray(op) && op[0] === 'moveTo' && op[1] === 960 && op[2] === 540));

  ops.length = 0;
  assert.equal(annotate.applyCustomEventToCanvas(ctx, 1920, 1080, {
    eventData: {
      type: 'sync_history',
      history: [
        { type: 'rect', color: '#facc15', width: 8, x1: 0.1, y1: 0.2, x2: 0.3, y2: 0.4 },
        { type: 'ellipse', color: '#06b6d4', width: 4, x1: 0.0, y1: 0.0, x2: 0.5, y2: 0.5 },
        { type: 'arrow', color: '#ffffff', width: 14, x1: 0.1, y1: 0.1, x2: 0.5, y2: 0.5 }
      ]
    }
  }), true);
  assert.ok(ops.some((op) => Array.isArray(op) && op[0] === 'clearRect'));
  assert.ok(ops.some((op) => Array.isArray(op) && op[0] === 'strokeRect'));
  assert.ok(ops.some((op) => Array.isArray(op) && op[0] === 'ellipse'));
  assert.ok(ops.includes('fill'));

  ops.length = 0;
  assert.equal(annotate.applyCustomEventToCanvas(ctx, 1920, 1080, { type: 'clear' }), true);
  assert.deepEqual(ops, [['clearRect', 0, 0, 1920, 1080]]);

  // 不正イベントや 0px キャンバスでは描画せず false
  assert.equal(annotate.applyCustomEventToCanvas(ctx, 0, 1080, { type: 'clear' }), false);
  assert.equal(annotate.applyCustomEventToCanvas(ctx, 1920, 1080, { type: 'bogus' }), false);
});

test('pad.js invariant: /api/chatcanvas/share only sends composeFinalCanvas() output and BroadcastCustomEvent only sends sanitized annotate payloads (REQ-01)', () => {
  const padSource = fs.readFileSync(path.join(__dirname, '..', 'js', 'pad.js'), 'utf8');

  // /api/chatcanvas/share は shareComposedImage 内の 1 箇所のみ
  const shareMatches = padSource.match(/\/api\/chatcanvas\/share/g) || [];
  assert.equal(shareMatches.length, 1, 'Expected exactly one /api/chatcanvas/share endpoint call in pad.js');

  // shareComposedImage は必ず Blur.composeFinalCanvas() を呼ぶ
  const shareFnMatch = padSource.match(/async function shareComposedImage\(\)[\s\S]*?^  \}/m);
  assert.ok(shareFnMatch, 'shareComposedImage function must exist');
  assert.ok(shareFnMatch[0].includes('Blur.composeFinalCanvas('), 'shareComposedImage must compose via Blur.composeFinalCanvas()');

  // BroadcastCustomEvent 送信は validateCustomEventPayload で検証したペイロードのみ許可
  const broadcastMatches = padSource.match(/BroadcastCustomEvent/g) || [];
  assert.equal(broadcastMatches.length, 1, 'BroadcastCustomEvent must be funneled through a single helper in pad.js');
});

test('shouldClearOverlayAnnotations clears on unshare and re-share transitions while preserving unshared notes (M-2 / REQ-06 / A11)', () => {
  // active: true -> false（共有解除・Fail-Closed）はクリア
  assert.equal(annotate.shouldClearOverlayAnnotations(true, '1:100', false, null), true);
  // active: true -> true で (seq, updated_at) キー変化（別画像への再共有）はクリア
  assert.equal(annotate.shouldClearOverlayAnnotations(true, '1:100', true, '2:200'), true);
  assert.equal(annotate.shouldClearOverlayAnnotations(true, '1:100', true, '1:200'), true);
  // active: true -> true で同一キー（SSE 再接続再同期など）は維持
  assert.equal(annotate.shouldClearOverlayAnnotations(true, '1:100', true, '1:100'), false);
  // active: false -> false（未共有継続・SSE 切断再接続）は維持
  assert.equal(annotate.shouldClearOverlayAnnotations(false, null, false, null), false);
  // active: false -> true（初回共有受信）は維持
  assert.equal(annotate.shouldClearOverlayAnnotations(false, null, true, '1:100'), false);
});

test('pad.js and overlay.js invariants for M-1 (cancel sync), M-2 (SSE annotation clear), and L-1 (clear button)', () => {
  const padSource = fs.readFileSync(path.join(__dirname, '..', 'js', 'pad.js'), 'utf8');
  const overlaySource = fs.readFileSync(path.join(__dirname, '..', 'js', 'overlay.js'), 'utf8');

  // M-1: cancelAnnotateStroke は syncOverlay 有効時に syncAnnotateHistoryToOBS() を呼ぶ
  const cancelFnMatch = padSource.match(/function cancelAnnotateStroke\([^)]*\)[\s\S]*?^  \}/m);
  assert.ok(cancelFnMatch, 'cancelAnnotateStroke must exist');
  assert.ok(cancelFnMatch[0].includes('syncAnnotateHistoryToOBS()'), 'cancelAnnotateStroke must resync OBS overlay on stroke cancel');
  assert.ok(padSource.includes('cancelAnnotateStroke({ syncOverlay: false })'), 'clearAnnotateLayer must avoid double-send with syncOverlay: false');

  // L-1: btnAnnotateClear は OBS 接続中であればローカル履歴 0 件でも押下可能
  assert.ok(
    padSource.includes('btnAnnotateClear.disabled = !Annotate || !annotateHistory || (!isConnected && annotateHistory.count() === 0);'),
    'btnAnnotateClear must remain enabled while connected even with 0 local strokes'
  );

  // M-2: overlay.js は共有解除・再共有遷移時に clearAnnotationCanvas() を呼ぶ
  assert.ok(overlaySource.includes('function clearAnnotationCanvas()'), 'overlay.js must define clearAnnotationCanvas()');
  assert.ok(overlaySource.includes('shouldClearAnnotationsOnTransition('), 'overlay.js must check state transitions for annotation clearing');
});

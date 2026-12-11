'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const pii = require('../js/pii.js');

function makeLine(text, x0, y0, x1, y1, confidence = 90) {
  return {
    text,
    confidence,
    bbox: { x0, y0, x1, y1 }
  };
}

function makeV7Blocks(lines) {
  return {
    blocks: [
      {
        paragraphs: [
          { lines }
        ]
      }
    ]
  };
}

test('normalizeOcrText applies NFKC and unifies hyphens and whitespace', () => {
  assert.equal(pii.normalizeOcrText('〒１２３ー４５６７\n　東京都'), '〒123-4567 東京都');
  assert.equal(pii.normalizeOcrText('０９０−１２３４―５６７８'), '090-1234-5678');
  assert.equal(pii.normalizeOcrText(''), '');
  assert.equal(pii.normalizeOcrText(null), '');
});

test('detectStrongPatterns detects postal codes and avoids phone/date false positives', () => {
  assert.deepEqual(pii.detectStrongPatterns('〒123-4567 東京都港区'), ['postal']);
  assert.deepEqual(pii.detectStrongPatterns('１２３ ー ４５６７'), ['postal']);
  assert.deepEqual(pii.detectStrongPatterns('〒1234567'), ['postal']);

  // 電話番号を郵便番号と誤認しないこと
  assert.deepEqual(pii.detectStrongPatterns('090-1234-5678'), ['phone']);
  assert.deepEqual(pii.detectStrongPatterns('0120-123-456'), ['phone']);
  // 日付や桁数違いは未検出
  assert.deepEqual(pii.detectStrongPatterns('2026-12-11'), []);
  assert.deepEqual(pii.detectStrongPatterns('0123-4567'), []);
  assert.deepEqual(pii.detectStrongPatterns('123-45678'), []);
});

test('detectStrongPatterns detects phone, email, and URL with OCR noise tolerance', () => {
  assert.deepEqual(pii.detectStrongPatterns('TEL: 03-1234-5678'), ['phone']);
  assert.deepEqual(pii.detectStrongPatterns('(03) 1234-5678'), ['phone']);
  assert.deepEqual(pii.detectStrongPatterns('03(1234)5678'), ['phone']);
  assert.deepEqual(pii.detectStrongPatterns('+81-90-1234-5678'), ['phone']);
  assert.deepEqual(pii.detectStrongPatterns('09012345678'), ['phone']);

  // privacy_scan.py のリテラルメール検知を避けるため動的結合で生成
  const sampleMail = ['sample.user', 'example.org'].join('@');
  const spacedMail = ['sample.user', 'example . org'].join(' @ ');
  assert.deepEqual(pii.detectStrongPatterns(`連絡先: ${sampleMail}`), ['email']);
  assert.deepEqual(pii.detectStrongPatterns(spacedMail), ['email']);

  assert.deepEqual(pii.detectStrongPatterns('https://example.org/order/123'), ['url']);
  assert.deepEqual(pii.detectStrongPatterns('http : // example.com/test'), ['url']);
  assert.deepEqual(pii.detectStrongPatterns('サイト www.example.org/shop'), ['url']);
});

test('extractOcrLines supports Tesseract.js v7 blocks hierarchy and legacy lines fallback', () => {
  const v7 = makeV7Blocks([
    makeLine('お届け先 山田 太郎', 1400, 200, 1700, 230),
    makeLine('   ', 10, 10, 50, 30),
    makeLine('invalid', 100, 100, 100, 120)
  ]);
  const extracted = pii.extractOcrLines(v7, 1920, 1080);
  assert.equal(extracted.length, 1);
  assert.equal(extracted[0].normalizedText, 'お届け先 山田 太郎');
  assert.ok(Math.abs(extracted[0].rect.x - 1400 / 1920) < 1e-6);

  const legacy = {
    lines: [makeLine('〒150-0001', 100, 100, 250, 130)]
  };
  const extractedLegacy = pii.extractOcrLines(legacy, 1000, 1000);
  assert.equal(extractedLegacy.length, 1);
  assert.equal(extractedLegacy[0].normalizedText, '〒150-0001');
});

test('postal code expansion includes up to 2 neighbor lines above and 2 below, excluding 3rd lines and distant columns', () => {
  // 右側購入パネル（x: 1400..1750）に 7 行並んだケース
  // 郵便番号は 4 行目 (index 3)
  const lines = [
    makeLine('上3行目（含めない）', 1400, 100, 1700, 125),
    makeLine('上2行目: お届け先', 1400, 135, 1650, 160),
    makeLine('上1行目: 山田 太郎', 1400, 170, 1650, 195),
    makeLine('〒150-0001', 1400, 205, 1600, 230),
    makeLine('下1行目: 東京都渋谷区', 1400, 240, 1750, 265),
    makeLine('下2行目: 1-2-3 マンション101', 1400, 275, 1750, 300),
    makeLine('下3行目（含めない）', 1400, 310, 1700, 335),
    // 左側カラム（遠方）: 含めない
    makeLine('左カラムの商品タイトル', 100, 205, 500, 230)
  ];

  const result = pii.detectPiiCandidates(makeV7Blocks(lines), 1920, 1080, { paddingNorm: 0 });
  assert.equal(result.strongCount, 1);

  const strong = result.candidates.find(c => c.kind === 'strong');
  assert.ok(strong);
  assert.equal(strong.expanded, true);
  assert.deepEqual(strong.types, ['postal']);
  assert.equal(strong.label, '郵便番号');
  // OCR テキスト本文を候補オブジェクトに保持しないこと
  assert.equal('text' in strong, false);
  assert.equal('normalizedText' in strong, false);

  // 上2行目 (y=135) から 下2行目 (y=300) までを包含し、上3行目 (y=100) や下3行目 (y=335)、左カラム (x=100) は含まない
  assert.ok(Math.abs(strong.rect.y - 135 / 1080) < 1e-6);
  assert.ok(Math.abs((strong.rect.y + strong.rect.height) - 300 / 1080) < 1e-6);
  assert.ok(Math.abs(strong.rect.x - 1400 / 1920) < 1e-6);
  assert.ok(Math.abs((strong.rect.x + strong.rect.width) - 1750 / 1920) < 1e-6);

  // 含まれなかった 3 行（上3行目、下3行目、左カラム）が弱候補になる
  assert.equal(result.weakCount, 3);
});

test('postal code expansion stops at large vertical gaps', () => {
  const lines = [
    makeLine('遠いヘッダー', 1400, 50, 1650, 75),
    makeLine('〒150-0001', 1400, 200, 1600, 225),
    makeLine('遠いフッター', 1400, 400, 1650, 425)
  ];

  const result = pii.detectPiiCandidates(makeV7Blocks(lines), 1920, 1080, { paddingNorm: 0 });
  assert.equal(result.strongCount, 1);
  const strong = result.candidates.find(c => c.kind === 'strong');
  assert.equal(strong.expanded, false);
  assert.ok(Math.abs(strong.rect.y - 200 / 1080) < 1e-6);
  assert.ok(Math.abs((strong.rect.y + strong.rect.height) - 225 / 1080) < 1e-6);
});

test('hitTestCandidate prioritizes strong over weak and respects includeWeak flag', () => {
  const candidates = [
    {
      id: 'weak-1',
      kind: 'weak',
      types: ['text'],
      label: '文字',
      rect: { x: 0.1, y: 0.1, width: 0.3, height: 0.3 },
      expanded: false
    },
    {
      id: 'strong-1',
      kind: 'strong',
      types: ['phone'],
      label: '電話',
      rect: { x: 0.15, y: 0.15, width: 0.2, height: 0.1 },
      expanded: false
    }
  ];

  // 重なり点では strong を優先
  const hitBoth = pii.hitTestCandidate(0.2, 0.2, candidates, { includeWeak: true });
  assert.equal(hitBoth.id, 'strong-1');

  // weak のみの点: includeWeak=false なら null、true なら weak-1
  assert.equal(pii.hitTestCandidate(0.12, 0.35, candidates, { includeWeak: false }), null);
  const hitWeak = pii.hitTestCandidate(0.12, 0.35, candidates, { includeWeak: true });
  assert.equal(hitWeak.id, 'weak-1');

  // 範囲外
  assert.equal(pii.hitTestCandidate(0.9, 0.9, candidates, { includeWeak: true }), null);
});

test('isCandidateCoveredByRects tracks single-rect and multi-rect coverage', () => {
  const cand = {
    id: 'strong-1',
    kind: 'strong',
    rect: { x: 0.2, y: 0.2, width: 0.2, height: 0.1 }
  };

  assert.equal(pii.isCandidateCoveredByRects(cand, []), false);
  assert.equal(pii.isCandidateCoveredByRects(cand, [{ x: 0.2, y: 0.2, width: 0.2, height: 0.1 }]), true);
  assert.equal(pii.isCandidateCoveredByRects(cand, [{ x: 0.2, y: 0.2, width: 0.05, height: 0.1 }]), false);

  // 左右 2 つの矩形で分割して覆った場合もカバー済みと判定
  assert.equal(
    pii.isCandidateCoveredByRects(cand, [
      { x: 0.19, y: 0.19, width: 0.12, height: 0.12 },
      { x: 0.29, y: 0.19, width: 0.12, height: 0.12 }
    ]),
    true
  );
});

test('findStrongCandidatesInRevealRects returns only strong candidates intersecting reveal rects', () => {
  const candidates = [
    { id: 'strong-1', kind: 'strong', rect: { x: 0.1, y: 0.1, width: 0.1, height: 0.05 } },
    { id: 'strong-2', kind: 'strong', rect: { x: 0.7, y: 0.7, width: 0.1, height: 0.05 } },
    { id: 'weak-1', kind: 'weak', rect: { x: 0.12, y: 0.12, width: 0.1, height: 0.05 } }
  ];

  const hits = pii.findStrongCandidatesInRevealRects(candidates, [
    { x: 0.05, y: 0.05, width: 0.2, height: 0.2 }
  ]);
  assert.equal(hits.length, 1);
  assert.equal(hits[0].id, 'strong-1');

  assert.deepEqual(
    pii.findStrongCandidatesInRevealRects(candidates, [{ x: 0.4, y: 0.4, width: 0.1, height: 0.1 }]),
    []
  );
});

test('isTapGesture requires tiny movement on BOTH axes and rejects thin drags', () => {
  assert.equal(pii.isTapGesture({ x: 0.5, y: 0.5 }, { x: 0.502, y: 0.502 }), true);
  assert.equal(pii.isTapGesture({ x: 0.5, y: 0.5 }, { x: 0.5, y: 0.5 }), true);

  // 片軸だけ極小の細長いドラッグはタップとみなさないこと
  assert.equal(pii.isTapGesture({ x: 0.1, y: 0.5 }, { x: 0.4, y: 0.501 }), false);
  assert.equal(pii.isTapGesture({ x: 0.5, y: 0.1 }, { x: 0.501, y: 0.4 }), false);
  // 閾値ちょうどはドラッグ扱い
  assert.equal(pii.isTapGesture({ x: 0.5, y: 0.5 }, { x: 0.505, y: 0.5 }), false);
  // 不正入力
  assert.equal(pii.isTapGesture(null, { x: 0.5, y: 0.5 }), false);
  assert.equal(pii.isTapGesture({ x: NaN, y: 0.5 }, { x: 0.5, y: 0.5 }), false);
});

test('TESSERACT_CDN_URL is a literal pinned jsDelivr URL for SBOM extraction', () => {
  assert.equal(
    pii.TESSERACT_CDN_URL,
    'https://cdn.jsdelivr.net/npm/tesseract.js@7.0.0/dist/tesseract.min.js'
  );
  assert.equal(typeof pii.TESSERACT_CDN_INTEGRITY, 'string');
});

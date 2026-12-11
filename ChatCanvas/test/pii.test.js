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
  // 日付は未検出、郵便番号桁数違いの数字ハイフン羅列は郵便番号ではなく number_seq として検出
  assert.deepEqual(pii.detectStrongPatterns('2026-12-11'), []);
  assert.deepEqual(pii.detectStrongPatterns('0123-4567'), ['number_seq']);
  assert.deepEqual(pii.detectStrongPatterns('123-45678'), ['number_seq']);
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

test('postal code expansion does not bleed across column gutter into center product column', () => {
  // EC 商品ページ 1920x1080:
  // 中央カラム (x: 800..1360) と右側購入パネル (x: 1420..1740) の間は 60px のみ
  const lines = [
    // 中央カラム（別カラム・水平非重複）: 巻き込まないこと
    makeLine('商品名: ワイヤレスヘッドホン 高音質モデル', 800, 170, 1360, 195),
    makeLine('価格: 12,800円 送料無料', 800, 205, 1360, 230),
    makeLine('在庫あり・明日中にお届け', 800, 240, 1360, 265),
    // 右側購入パネル（同一カラム・水平重複）: 巻き込むこと
    makeLine('お届け先 山田 太郎', 1420, 170, 1720, 195),
    makeLine('〒150-0001', 1420, 205, 1580, 230),
    makeLine('東京都渋谷区道玄坂1-2-3', 1420, 240, 1740, 265)
  ];

  const result = pii.detectPiiCandidates(makeV7Blocks(lines), 1920, 1080, { paddingNorm: 0 });
  assert.equal(result.strongCount, 1);
  const strong = result.candidates.find(c => c.kind === 'strong');
  assert.ok(strong);
  assert.equal(strong.expanded, true);
  // 右側購入パネル (1420..1740) 内に厳密に収まり、中央カラム (x=800..1360) へ広がらないこと
  assert.ok(Math.abs(strong.rect.x - 1420 / 1920) < 1e-6);
  assert.ok(Math.abs((strong.rect.x + strong.rect.width) - 1740 / 1920) < 1e-6);
  assert.ok(strong.rect.width <= pii.POSTAL_MAX_CLUSTER_WIDTH_NORM);
  // 中央カラムの 3 行は弱候補のまま残ること
  assert.equal(result.weakCount, 3);
});

test('postal code expansion enforces max cluster width even when an adjacent line spans across columns', () => {
  // OCR が別カラムと結合して異常に横長な行 (x: 300..1700, 幅 73%) を隣接行として出力したケース
  const lines = [
    makeLine('商品画像キャプションと購入パネルが誤結合された横長行', 300, 170, 1700, 195),
    makeLine('〒150-0001', 1420, 205, 1580, 230),
    makeLine('東京都渋谷区1-2-3', 1420, 240, 1700, 265)
  ];

  const result = pii.detectPiiCandidates(makeV7Blocks(lines), 1920, 1080, { paddingNorm: 0 });
  assert.equal(result.strongCount, 1);
  const strong = result.candidates.find(c => c.kind === 'strong');
  assert.ok(strong);
  // 横長行は最大幅クランプで弾かれ、下1行目のみ取り込まれること
  assert.ok(strong.rect.width <= pii.POSTAL_MAX_CLUSTER_WIDTH_NORM);
  assert.ok(Math.abs(strong.rect.x - 1420 / 1920) < 1e-6);
  assert.ok(Math.abs(strong.rect.y - 205 / 1080) < 1e-6);
  assert.ok(Math.abs((strong.rect.y + strong.rect.height) - 265 / 1080) < 1e-6);
});

test('mergePiiCandidateResults combines normal, inverted, and upscaled header passes without duplicates', () => {
  // Pass 1: 通常画像で右側購入パネルの郵便番号を検出
  const pass1 = pii.detectPiiCandidates(
    makeV7Blocks([
      makeLine('お届け先 山田 太郎', 1420, 170, 1700, 195),
      makeLine('〒150-0001', 1420, 205, 1580, 230),
      makeLine('商品説明テキスト', 800, 300, 1200, 330)
    ]),
    1920,
    1080,
    { paddingNorm: 0 }
  );

  // Pass 2: 反転画像で左上暗背景ヘッダーの郵便番号を検出
  const pass2 = pii.detectPiiCandidates(
    makeV7Blocks([
      makeLine('お届け先 佐藤', 120, 15, 280, 32),
      makeLine('〒100-0001', 120, 35, 250, 52)
    ]),
    1920,
    1080,
    { paddingNorm: 0 }
  );

  // Pass 3: ヘッダー 2 倍拡大（座標系 3840x2160）でも同一ヘッダー郵便番号を再検出
  const pass3 = pii.detectPiiCandidates(
    makeV7Blocks([
      makeLine('お届け先 佐藤', 240, 30, 560, 64),
      makeLine('〒100-0001', 240, 70, 500, 104),
      makeLine('検索バー', 800, 40, 1200, 80)
    ]),
    3840,
    2160,
    { paddingNorm: 0 }
  );

  const merged = pii.mergePiiCandidateResults([pass1, pass2, pass3]);
  // 右側パネル + 左上ヘッダーの 2 件（Pass 2 と Pass 3 の重複は 1 件に統合）
  assert.equal(merged.strongCount, 2);
  const strongs = merged.candidates.filter(c => c.kind === 'strong');
  assert.equal(strongs.length, 2);
  // どちらも最大幅以内に収まり、OCR 生テキストを保持しないこと
  strongs.forEach((s) => {
    assert.ok(s.rect.width <= pii.POSTAL_MAX_CLUSTER_WIDTH_NORM);
    assert.equal('text' in s, false);
    assert.equal('normalizedText' in s, false);
  });
  // 弱候補は商品説明 + 検索バーの 2 件
  assert.equal(merged.weakCount, 2);
});

test('word-based segmentation keeps postal candidate and weak candidates tight even when OCR line.bbox spans full screen', () => {
  function makeWord(text, x0, y0, x1, y1, confidence = 90) {
    return { text, confidence, bbox: { x0, y0, x1, y1 } };
  }

  // Tesseract が左右カラムを 1 本の横長 line.bbox (x: 120..1740, 画面幅 84%) にまとめて出力した実機再現ケース
  const crossColumnLines = [
    {
      text: '商品タイトル 高音質 お届け先 山田 太郎',
      confidence: 88,
      bbox: { x0: 120, y0: 170, x1: 1740, y1: 195 },
      words: [
        makeWord('商品タイトル', 120, 170, 500, 195),
        makeWord('高音質', 520, 170, 650, 195),
        makeWord('お届け先', 1420, 170, 1530, 195),
        makeWord('山田', 1540, 170, 1600, 195),
        makeWord('太郎', 1610, 170, 1680, 195)
      ]
    },
    {
      text: '価格 12,800円 〒 150-0001',
      confidence: 89,
      bbox: { x0: 120, y0: 205, x1: 1740, y1: 230 },
      words: [
        makeWord('価格', 120, 205, 220, 230),
        makeWord('12,800円', 230, 205, 400, 230),
        makeWord('〒', 1420, 205, 1442, 230),
        makeWord('150-0001', 1445, 205, 1580, 230)
      ]
    },
    {
      text: '在庫あり 東京都渋谷区 1-2-3',
      confidence: 87,
      bbox: { x0: 120, y0: 240, x1: 1740, y1: 265 },
      words: [
        makeWord('在庫あり', 120, 240, 280, 265),
        makeWord('東京都渋谷区', 1420, 240, 1650, 265),
        makeWord('1-2-3', 1658, 240, 1740, 265)
      ]
    }
  ];

  const result = pii.detectPiiCandidates(makeV7Blocks(crossColumnLines), 1920, 1080, { paddingNorm: 0 });
  assert.equal(result.strongCount, 1);

  const strong = result.candidates.find(c => c.kind === 'strong');
  assert.ok(strong);
  assert.equal(strong.expanded, true);
  // 郵便番号候補は右側パネルの単語群 (x: 1420..1740, y: 170..265) のみに収まること
  assert.ok(Math.abs(strong.rect.x - 1420 / 1920) < 1e-6);
  assert.ok(Math.abs((strong.rect.x + strong.rect.width) - 1740 / 1920) < 1e-6);
  assert.ok(Math.abs(strong.rect.y - 170 / 1080) < 1e-6);
  assert.ok(Math.abs((strong.rect.y + strong.rect.height) - 265 / 1080) < 1e-6);
  assert.ok(strong.rect.width <= pii.POSTAL_MAX_CLUSTER_WIDTH_NORM);

  // 弱候補（左側カラムの 3 セグメント）も横長帯にならず左側カラム幅に収まること
  const weaks = result.candidates.filter(c => c.kind === 'weak');
  assert.equal(weaks.length, 3);
  weaks.forEach((w) => {
    assert.ok(w.rect.x + w.rect.width <= 700 / 1920);
  });
});

test('3-pass merge preserves both header and right-panel strong candidates across passes', () => {
  function makeWord(text, x0, y0, x1, y1) {
    return { text, confidence: 90, bbox: { x0, y0, x1, y1 } };
  }

  // Pass 1 (通常画像): 右側購入パネルのみ検出
  const pass1 = pii.detectPiiCandidates(
    makeV7Blocks([
      {
        text: '商品画像 〒150-0001',
        confidence: 90,
        bbox: { x0: 100, y0: 205, x1: 1600, y1: 230 },
        words: [
          makeWord('商品画像', 100, 205, 300, 230),
          makeWord('〒150-0001', 1420, 205, 1600, 230)
        ]
      }
    ]),
    1920,
    1080,
    { paddingNorm: 0 }
  );

  // Pass 2 (反転画像): 強パターン未検出
  const pass2 = pii.detectPiiCandidates(makeV7Blocks([]), 1920, 1080, { paddingNorm: 0 });

  // Pass 3 (ヘッダー 2 倍拡大): 左上ヘッダーのみ検出（座標系 3840x2160）
  const pass3 = pii.detectPiiCandidates(
    makeV7Blocks([
      {
        text: 'ロゴ 〒100-0001 検索',
        confidence: 90,
        bbox: { x0: 40, y0: 60, x1: 3000, y1: 96 },
        words: [
          makeWord('ロゴ', 40, 60, 160, 96),
          makeWord('〒100-0001', 420, 60, 680, 96),
          makeWord('検索', 1400, 60, 1560, 96)
        ]
      }
    ]),
    3840,
    2160,
    { paddingNorm: 0 }
  );

  const merged = pii.mergePiiCandidateResults([pass1, pass2, pass3]);
  assert.equal(merged.strongCount, 2);
  const strongs = merged.candidates.filter(c => c.kind === 'strong').sort((a, b) => a.rect.x - b.rect.x);
  // 左上ヘッダー (x ≈ 210/1920) と 右側パネル (x ≈ 1420/1920) の両方が残ること
  assert.ok(Math.abs(strongs[0].rect.x - 420 / 3840) < 1e-6);
  assert.ok(Math.abs(strongs[1].rect.x - 1420 / 1920) < 1e-6);
});

test('expandPostalLineRect terminates without floating-point infinite loop on 1920x1080 words x0:19..35 and x0:39..139', () => {
  const data = makeV7Blocks([
    {
      text: '〒 150-0001',
      confidence: 90,
      bbox: { x0: 19, y0: 20, x1: 139, y1: 44 },
      words: [
        { text: '〒', confidence: 90, bbox: { x0: 19, y0: 20, x1: 35, y1: 44 } },
        { text: '150-0001', confidence: 90, bbox: { x0: 39, y0: 20, x1: 139, y1: 44 } }
      ]
    }
  ]);

  const result = pii.detectPiiCandidates(data, 1920, 1080, { paddingNorm: 0 });
  assert.equal(result.strongCount, 1);
  const strong = result.candidates.find(c => c.kind === 'strong');
  assert.ok(strong);
  assert.ok(Math.abs(strong.rect.x - 19 / 1920) < 1e-6);
  assert.ok(Math.abs((strong.rect.x + strong.rect.width) - 139 / 1920) < 1e-6);
});

test('same-segment postal and phone patterns do not drop phone region when separated beyond postal maxWidth', () => {
  // 同一セグメント内に郵便番号 (x: 100..220) と電話番号 (x: 620..800) が混在し、
  // postalMaxWidthNorm=0.20 により郵便番号拡張が電話番号まで届かないケースでも電話番号候補が欠落しないこと
  const data = makeV7Blocks([
    {
      text: '〒150-0001 東京都渋谷区道玄坂一丁目二番三号マンション一〇一号室 TEL 03-1234-5678',
      confidence: 90,
      bbox: { x0: 100, y0: 200, x1: 800, y1: 225 },
      words: [
        { text: '〒150-0001', confidence: 90, bbox: { x0: 100, y0: 200, x1: 220, y1: 225 } },
        { text: '東京都渋谷区道玄坂一丁目二番三号マンション一〇一号室', confidence: 90, bbox: { x0: 230, y0: 200, x1: 560, y1: 225 } },
        { text: 'TEL', confidence: 90, bbox: { x0: 570, y0: 200, x1: 610, y1: 225 } },
        { text: '03-1234-5678', confidence: 90, bbox: { x0: 620, y0: 200, x1: 800, y1: 225 } }
      ]
    }
  ]);

  const result = pii.detectPiiCandidates(data, 1920, 1080, {
    paddingNorm: 0,
    postalMaxWidthNorm: 0.20
  });
  assert.equal(result.strongCount, 2);
  const postalCand = result.candidates.find(c => c.kind === 'strong' && c.types.includes('postal'));
  const phoneCand = result.candidates.find(c => c.kind === 'strong' && c.types.includes('phone'));
  assert.ok(postalCand);
  assert.ok(phoneCand);
  assert.deepEqual(postalCand.types, ['postal']);
  assert.deepEqual(phoneCand.types, ['phone']);
  assert.ok(Math.abs(phoneCand.rect.x - 620 / 1920) < 1e-6);
  assert.ok(Math.abs((phoneCand.rect.x + phoneCand.rect.width) - 800 / 1920) < 1e-6);
});

test('detectStrongPatterns catches postal OCR variants (dashes, spaces, lookalikes, mark misreads)', () => {
  // ハイフン類の表記ゆれ（波ダッシュ・チルダ・漢数字一・アンダースコア・中黒）
  assert.deepEqual(pii.detectStrongPatterns('150〜0001'), ['postal']);
  assert.deepEqual(pii.detectStrongPatterns('150～0001'), ['postal']);
  assert.deepEqual(pii.detectStrongPatterns('150~0001'), ['postal']);
  assert.deepEqual(pii.detectStrongPatterns('150一0001'), ['postal']);
  assert.deepEqual(pii.detectStrongPatterns('150_0001'), ['postal']);
  assert.deepEqual(pii.detectStrongPatterns('150・0001'), ['postal']);

  // 数字間の空白混入
  assert.deepEqual(pii.detectStrongPatterns('1 5 0 - 0 0 0 1'), ['postal']);
  assert.deepEqual(pii.detectStrongPatterns('15 0-00 01'), ['postal']);

  // 文脈限定の OCR 誤読文字（O/o/〇→0, l/I→1, S→5, B→8）
  assert.deepEqual(pii.detectStrongPatterns('15O-0001'), ['postal']);
  assert.deepEqual(pii.detectStrongPatterns('l50-0001'), ['postal']);
  assert.deepEqual(pii.detectStrongPatterns('1S0-0001'), ['postal']);
  assert.deepEqual(pii.detectStrongPatterns('150-B001'), ['postal']);
  assert.deepEqual(pii.detectStrongPatterns('〒15O-000l'), ['postal']);

  // 〒 の有無・誤読（干/于/テ）およびハイフン欠落
  assert.deepEqual(pii.detectStrongPatterns('〒 150 0001'), ['postal']);
  assert.deepEqual(pii.detectStrongPatterns('〒 15O 000l'), ['postal']);
  assert.deepEqual(pii.detectStrongPatterns('干150-0001'), ['postal']);
  assert.deepEqual(pii.detectStrongPatterns('テ 150-0001'), ['postal']);
});

test('detectStrongPatterns avoids false positives on prices, model numbers, and SKUs', () => {
  // 価格・価格帯
  assert.deepEqual(pii.detectStrongPatterns('¥1,280'), []);
  assert.deepEqual(pii.detectStrongPatterns('12,800円'), []);
  assert.deepEqual(pii.detectStrongPatterns('500~1000円'), []);
  assert.deepEqual(pii.detectStrongPatterns('¥500-1000'), []);

  // 型番・SKU・英字連結コード
  assert.deepEqual(pii.detectStrongPatterns('ISO-1000'), []);
  assert.deepEqual(pii.detectStrongPatterns('USB-2024'), []);
  assert.deepEqual(pii.detectStrongPatterns('PRO-1234'), []);
  assert.deepEqual(pii.detectStrongPatterns('WH-1000XM5'), []);
  assert.deepEqual(pii.detectStrongPatterns('AB150-0001'), []);
  assert.deepEqual(pii.detectStrongPatterns('150-0001X'), []);
  assert.deepEqual(pii.detectStrongPatterns('JAN: 4901234567890'), []);
});

test('Pass 3 header postal code with OCR misread survives 3-pass merge alongside Pass 1 right panel', () => {
  const pass1 = pii.detectPiiCandidates(
    makeV7Blocks([
      {
        text: 'お届け先 〒150-0001',
        confidence: 92,
        bbox: { x0: 1420, y0: 205, x1: 1650, y1: 230 },
        words: [
          { text: 'お届け先', confidence: 92, bbox: { x0: 1420, y0: 205, x1: 1510, y1: 230 } },
          { text: '〒150-0001', confidence: 92, bbox: { x0: 1520, y0: 205, x1: 1650, y1: 230 } }
        ]
      }
    ]),
    1920,
    1080,
    { paddingNorm: 0 }
  );
  const pass2 = pii.detectPiiCandidates(makeV7Blocks([]), 1920, 1080, { paddingNorm: 0 });
  // Pass 3（2 倍拡大ヘッダー）で小文字白抜き郵便番号が「〒 15O 〜 000l」と誤読されたケース
  const pass3 = pii.detectPiiCandidates(
    makeV7Blocks([
      {
        text: 'お届け先 〒 15O 〜 000l',
        confidence: 70,
        bbox: { x0: 260, y0: 60, x1: 620, y1: 92 },
        words: [
          { text: 'お届け先', confidence: 75, bbox: { x0: 260, y0: 60, x1: 380, y1: 92 } },
          { text: '〒', confidence: 68, bbox: { x0: 390, y0: 60, x1: 420, y1: 92 } },
          { text: '15O', confidence: 65, bbox: { x0: 425, y0: 60, x1: 490, y1: 92 } },
          { text: '〜', confidence: 60, bbox: { x0: 495, y0: 60, x1: 520, y1: 92 } },
          { text: '000l', confidence: 66, bbox: { x0: 525, y0: 60, x1: 620, y1: 92 } }
        ]
      }
    ]),
    3840,
    2160,
    { paddingNorm: 0 }
  );

  assert.equal(pass3.strongCount, 1);
  const merged = pii.mergePiiCandidateResults([pass1, pass2, pass3]);
  assert.equal(merged.strongCount, 2);
});

test('number_seq detects hyphenated digit sequences (order/member IDs, truncated postal) without duplicating postal/phone', () => {
  // 注文番号・会員番号・桁落ち郵便番号・OCR 誤読・空白/漢数字ハイフン混入
  assert.deepEqual(pii.detectStrongPatterns('注文番号 250-1234567-8901234'), ['number_seq']);
  assert.deepEqual(pii.detectStrongPatterns('会員ID: 1234-5678'), ['number_seq']);
  assert.deepEqual(pii.detectStrongPatterns('150-000'), ['number_seq']);
  assert.deepEqual(pii.detectStrongPatterns('15O-000'), ['number_seq']);
  assert.deepEqual(pii.detectStrongPatterns('1 2 3 - 4 5 6'), ['number_seq']);
  assert.deepEqual(pii.detectStrongPatterns('1234一5678'), ['number_seq']);

  // 既存種別（郵便番号・電話番号）に一致する場合は優先され二重登録されないこと
  assert.deepEqual(pii.detectStrongPatterns('〒150-0001'), ['postal']);
  assert.deepEqual(pii.detectStrongPatterns('090-1234-5678'), ['phone']);

  // 6 桁未満・日付・価格帯・型番は誤検出しないこと
  assert.deepEqual(pii.detectStrongPatterns('12-34'), []);
  assert.deepEqual(pii.detectStrongPatterns('123-45'), []);
  assert.deepEqual(pii.detectStrongPatterns('2026-12-11'), []);
  assert.deepEqual(pii.detectStrongPatterns('500~1000円'), []);
  assert.deepEqual(pii.detectStrongPatterns('¥500-1000'), []);
  assert.deepEqual(pii.detectStrongPatterns('ISO-1000'), []);
  assert.deepEqual(pii.detectStrongPatterns('AB1234-5678'), []);

  // 候補ラベルが「番号」になること
  const res = pii.detectPiiCandidates(
    makeV7Blocks([makeLine('注文番号 250-1234567-8901234', 100, 100, 500, 130)]),
    1920,
    1080,
    { paddingNorm: 0 }
  );
  assert.equal(res.strongCount, 1);
  const cand = res.candidates.find(c => c.kind === 'strong');
  assert.equal(cand.label, '番号');
  assert.deepEqual(cand.types, ['number_seq']);
});

test('number_seq does not swallow adjacent English words, prices, or primary strong patterns across spaces', () => {
  // 英単語と隣接したケース（o/O/l/S 等の誤読対象文字を含む単語に隣接）
  assert.deepEqual(pii.detectStrongPatterns('No 1234-5678'), ['number_seq']);
  assert.deepEqual(pii.detectStrongPatterns('Order No 250-1234567-8901234'), ['number_seq']);
  assert.deepEqual(pii.detectStrongPatterns('Tel 1234-5678'), ['number_seq']);
  assert.deepEqual(pii.detectStrongPatterns('1234-5678 Order'), ['number_seq']);
  assert.deepEqual(pii.detectStrongPatterns('1234-5678 Status'), ['number_seq']);

  // 価格数値と隣接したケース
  assert.deepEqual(pii.detectStrongPatterns('¥1280 1234-5678'), ['number_seq']);
  assert.deepEqual(pii.detectStrongPatterns('1234-5678 500円'), ['number_seq']);

  // 既存強パターンと隣接したケース（両方検出されること）
  assert.deepEqual(pii.detectStrongPatterns('〒150-0001 1234-5678'), ['postal', 'number_seq']);
  assert.deepEqual(pii.detectStrongPatterns('090-1234-5678 1234-5678'), ['phone', 'number_seq']);

  // 区切り記号を含まない長い数字列でも早期リターンで高速かつ未検出になること
  assert.deepEqual(pii.detectStrongPatterns('1 '.repeat(2000) + '9'), []);
});

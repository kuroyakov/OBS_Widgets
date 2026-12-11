/**
 * ChatCanvas/js/pii.js
 * 編集ブラウザ内での個人情報チェック補助（OCR 結果の正規化・パターン検出・
 * 郵便番号周辺クラスタ拡張・候補ヒットテスト・見せる領域重複判定）。
 * ブラウザ (window.ChatCanvasPii) と Node.js (CommonJS) の双方で利用可能な純粋ロジック。
 *
 * 不変条件:
 * - 解析・判定はすべてブラウザ内メモリで完結し、OCR テキストを外部送信・永続保存しない。
 * - 候補矩形はプレビュー重ね描き専用であり、composeFinalCanvas() の出力へは一切焼き込まない。
 */
(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) {
    module.exports = api;
  }
  if (root) {
    root.ChatCanvasPii = api;
  }
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  const TESSERACT_VERSION = '7.0.0';
  const TESSERACT_CDN_URL = 'https://cdn.jsdelivr.net/npm/tesseract.js@7.0.0/dist/tesseract.min.js';
  const TESSERACT_CDN_INTEGRITY = 'sha384-2BQ3U3OdKOb0Uczxqr41I9UvZkzr4V9Hv8uSzMMZAlmhsFClvdZX5wi5fDCzG+tM';
  const TESSERACT_LANG = 'jpn+eng';

  const POSTAL_MAX_NEIGHBOR_LINES = 2;
  const POSTAL_MAX_CLUSTER_WIDTH_NORM = 0.35;
  const POSTAL_SAME_ROW_MAX_GAP_NORM = 0.025;
  const WORD_SEGMENT_MIN_GAP_NORM = 0.015;
  const WORD_SEGMENT_MAX_GAP_NORM = 0.028;
  const WEAK_MAX_SEGMENT_WIDTH_NORM = 0.45;
  const CANDIDATE_PADDING_NORM = 0.004;
  const COVERAGE_RATIO_THRESHOLD = 0.85;
  const DEFAULT_MAX_TAP_DELTA_NORM = 0.005;

  const PATTERN_LABELS = Object.freeze({
    postal: '郵便番号',
    phone: '電話',
    email: 'メール',
    url: 'URL',
    number_seq: '番号'
  });

  const PATTERN_ORDER = ['postal', 'phone', 'email', 'url', 'number_seq'];

  function clamp01(value) {
    if (typeof value !== 'number' || !Number.isFinite(value)) return 0;
    if (value < 0) return 0;
    if (value > 1) return 1;
    return value;
  }

  /**
   * OCR テキストを NFKC 正規化し、ハイフン類・空白を統一する。
   */
  function normalizeOcrText(text) {
    if (typeof text !== 'string') return '';
    return text
      .normalize('NFKC')
      .replace(/[\u2010\u2011\u2012\u2013\u2014\u2015\u2212\u30FC\uFF0D\uFE63\uFF70]/g, '-')
      .replace(/[\r\n\t\u00A0\u3000]+/g, ' ')
      .replace(/\s{2,}/g, ' ')
      .trim();
  }

  function isAsciiDigit(ch) {
    return ch >= '0' && ch <= '9';
  }

  function isAsciiLetter(ch) {
    return (ch >= 'A' && ch <= 'Z') || (ch >= 'a' && ch <= 'z');
  }

  function countAsciiDigits(str) {
    let count = 0;
    for (let i = 0; i < str.length; i++) {
      if (isAsciiDigit(str[i])) count += 1;
    }
    return count;
  }

  function isValidPostalLookalike(prefixRaw, suffixRaw, hasPostalMark) {
    const prefix = prefixRaw.replace(/\s+/g, '');
    const suffix = suffixRaw.replace(/\s+/g, '');
    if (prefix.length !== 3 || suffix.length !== 4) return false;
    const prefixDigits = countAsciiDigits(prefix);
    const suffixDigits = countAsciiDigits(suffix);
    const totalDigits = prefixDigits + suffixDigits;
    if (hasPostalMark) {
      return prefixDigits >= 1 && suffixDigits >= 1 && totalDigits >= 4;
    }
    return prefixDigits >= 1 && suffixDigits >= 2 && totalDigits >= 5;
  }

  function findPostalMatches(norm) {
    const matches = [];
    const seenSpans = new Set();

    function addSpan(start, end) {
      const key = `${start}:${end}`;
      if (seenSpans.has(key)) return;
      seenSpans.add(key);
      matches.push({ type: 'postal', start, end });
    }

    // 1. 区切り記号あり: 3 桁 + ハイフン類（ダッシュ・波ダッシュ・長音・漢数字「一」・中黒等）+ 4 桁
    // 数字間の空白および文脈限定の OCR 誤読文字（O/o/〇→0, l/I/|→1, S/s→5, B→8）を許容
    const d = '[0-9Oo〇lI|SsB]';
    const sepRe = new RegExp(
      `(?:([〒干于テ])\\s*)?(${d}\\s*${d}\\s*${d})\\s*[-~〜～一_・·=]\\s*(${d}\\s*${d}\\s*${d}\\s*${d})`,
      'g'
    );
    let m;
    while ((m = sepRe.exec(norm)) !== null) {
      const fullMatch = m[0];
      const mark = m[1] || '';
      const prefixRaw = m[2];
      const suffixRaw = m[3];
      const start = m.index;
      const end = start + fullMatch.length;
      const hasMark = Boolean(mark);
      const prevCh = start > 0 ? norm[start - 1] : '';
      const nextCh = end < norm.length ? norm[end] : '';

      if (!hasMark) {
        if (isAsciiDigit(prevCh) || isAsciiLetter(prevCh) || prevCh === '-' || prevCh === '¥' || prevCh === '$' || prevCh === ',') {
          continue;
        }
      }
      if (isAsciiDigit(nextCh) || isAsciiLetter(nextCh) || nextCh === '-' || nextCh === ',' || nextCh === '円') {
        continue;
      }
      if (!isValidPostalLookalike(prefixRaw, suffixRaw, hasMark)) {
        continue;
      }
      addSpan(start, end);
    }

    // 2. 〒（または誤読の 干/于/テ）付き 7 桁（ハイフン欠落・空白区切り許容: 〒1500001 / 〒 150 0001）
    const mark7Re = new RegExp(
      `([〒干于テ])\\s*(${d}\\s*${d}\\s*${d})\\s*(${d}\\s*${d}\\s*${d}\\s*${d})`,
      'g'
    );
    while ((m = mark7Re.exec(norm)) !== null) {
      const mark = m[1];
      const prefixRaw = m[2];
      const suffixRaw = m[3];
      const start = m.index;
      const end = start + m[0].length;
      const nextCh = end < norm.length ? norm[end] : '';
      if (isAsciiDigit(nextCh) || isAsciiLetter(nextCh) || nextCh === '-' || nextCh === ',' || nextCh === '円') {
        continue;
      }
      if (!isValidPostalLookalike(prefixRaw, suffixRaw, true)) {
        continue;
      }
      // 「テ」誤読＋ハイフン無しは誤検出防止のため実数字 6 桁以上を要求
      if (mark === 'テ') {
        const digitsOnly = countAsciiDigits(prefixRaw) + countAsciiDigits(suffixRaw);
        if (digitsOnly < 6) continue;
      }
      // 既にパターン 1 で包含済みなら重複追加しない
      const alreadyCovered = matches.some((prev) => start >= prev.start && end <= prev.end);
      if (!alreadyCovered) {
        addSpan(start, end);
      }
    }

    return matches;
  }

  function findPhoneMatches(norm) {
    const matches = [];
    // 1. 区切り記号付き（ハイフン・括弧・スペース）の国内/国際番号
    const sepRe = /(?:\+81[\s-]*|0)(?:\(\d{1,4}\)|\d{1,4})[\s()-]+\d{1,4}[\s-]+\d{3,4}/g;
    let m;
    while ((m = sepRe.exec(norm)) !== null) {
      const start = m.index;
      const end = start + m[0].length;
      const prevCh = start > 0 ? norm[start - 1] : '';
      const nextCh = end < norm.length ? norm[end] : '';
      if (isAsciiDigit(prevCh) || isAsciiDigit(nextCh)) continue;

      const raw = m[0];
      const digits = raw.replace(/\D/g, '');
      if (raw.startsWith('+81')) {
        if (digits.length >= 11 && digits.length <= 12) {
          matches.push({ type: 'phone', start, end });
        }
      } else {
        if (digits.length >= 10 && digits.length <= 11) {
          matches.push({ type: 'phone', start, end });
        }
      }
    }

    // 2. 市外局番括弧形式: (03)1234-5678 / 03(1234)5678
    const parenRe = /(?:\(0\d{1,4}\)\s*\d{1,4}\s*-\s*\d{3,4}|0\d{1,4}\s*\(\d{1,4}\)\s*\d{3,4})/g;
    while ((m = parenRe.exec(norm)) !== null) {
      const start = m.index;
      const end = start + m[0].length;
      const prevCh = start > 0 ? norm[start - 1] : '';
      const nextCh = end < norm.length ? norm[end] : '';
      if (isAsciiDigit(prevCh) || isAsciiDigit(nextCh)) continue;
      const digits = m[0].replace(/\D/g, '');
      if (digits.length >= 10 && digits.length <= 11) {
        matches.push({ type: 'phone', start, end });
      }
    }

    // 3. ハイフンなしの明確な携帯・フリーダイヤル・IP 番号 (070/080/090/050 11桁, 0120 10桁)
    const compactRe = /(?:0[5789]0\d{8}|0120\d{6})/g;
    while ((m = compactRe.exec(norm)) !== null) {
      const start = m.index;
      const end = start + m[0].length;
      const prevCh = start > 0 ? norm[start - 1] : '';
      const nextCh = end < norm.length ? norm[end] : '';
      if (isAsciiDigit(prevCh) || isAsciiDigit(nextCh)) continue;
      matches.push({ type: 'phone', start, end });
    }

    return matches;
  }

  function findEmailMatches(norm) {
    const matches = [];
    const emailRe = /[A-Za-z0-9._%+-]+\s*@\s*[A-Za-z0-9-]+(?:\s*\.\s*[A-Za-z0-9-]+)*\s*\.\s*[A-Za-z]{2,}/g;
    let m;
    while ((m = emailRe.exec(norm)) !== null) {
      matches.push({ type: 'email', start: m.index, end: m.index + m[0].length });
    }
    return matches;
  }

  function findUrlMatches(norm) {
    const matches = [];
    const httpRe = /https?\s*:\s*\/\/\s*[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*(?:\/[^\s]*)?/gi;
    let m;
    while ((m = httpRe.exec(norm)) !== null) {
      matches.push({ type: 'url', start: m.index, end: m.index + m[0].length });
    }
    const wwwRe = /(?:^|[\s(「『【\[])(www\.[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+(?:\/[^\s]*)?)/gi;
    while ((m = wwwRe.exec(norm)) !== null) {
      const urlText = m[1];
      const start = m.index + (m[0].length - urlText.length);
      matches.push({ type: 'url', start, end: start + urlText.length });
    }
    return matches;
  }

  function isIsoDateString(raw) {
    const compact = raw.replace(/\s+/g, '');
    return /^(?:19|20)\d{2}[-](?:0?[1-9]|1[0-2])[-](?:0?[1-9]|[12]\d|3[01])$/.test(compact);
  }

  /**
   * 郵便番号・電話番号以外の「数字＋ハイフン羅列」（注文番号・会員番号・桁落ち郵便番号等、目安 6 桁以上）を検出する。
   * 既存の強パターン（郵便・電話・メール・URL）と重なる範囲は優先種別を残し二重登録しない。
   * 空白跨ぎで隣接する英単語・価格・既存強パターンを吸収しないよう、通常形式と単桁空白形式を分離して走査する。
   */
  function findNumberSeqMatches(norm, existingMatches) {
    const matches = [];
    // 区切り記号を含まない入力は早期リターンし、不要なバックトラッキングを回避する
    if (!/[-~〜～一_・·=]/.test(norm)) {
      return matches;
    }

    function tryAddCandidate(raw, start, end) {
      const prevCh = start > 0 ? norm[start - 1] : '';
      const nextCh = end < norm.length ? norm[end] : '';

      // 既に郵便番号・電話・メール・URL または先行する number_seq と重なる場合は二重登録しない
      if (
        existingMatches.some((prev) => start < prev.end && end > prev.start) ||
        matches.some((prev) => start < prev.end && end > prev.start)
      ) {
        return;
      }

      if (isAsciiDigit(prevCh) || isAsciiLetter(prevCh) || prevCh === '¥' || prevCh === '$' || prevCh === ',') {
        return;
      }
      if (isAsciiDigit(nextCh) || isAsciiLetter(nextCh) || nextCh === ',' || nextCh === '円') {
        return;
      }

      if (isIsoDateString(raw)) {
        return;
      }

      const groups = raw.split(/\s*[-~〜～一_・·=]\s*/).map((g) => g.replace(/\s+/g, ''));
      if (groups.length < 2) return;

      // 型番プレフィックス（ISO-1000 / USB-2024 等）を除外するため、2 文字以上の各グループに実数字を 1 桁以上要求
      for (let g = 0; g < groups.length; g++) {
        if (groups[g].length >= 2 && countAsciiDigits(groups[g]) === 0) {
          return;
        }
      }

      const joinedDigits = groups.join('');
      if (joinedDigits.length < 6) return;
      const realDigits = countAsciiDigits(joinedDigits);
      if (realDigits < Math.max(4, joinedDigits.length - 2)) return;

      matches.push({ type: 'number_seq', start, end });
    }

    // 1. グループ内に空白を含まない標準形式（隣接する英単語・価格数値・既存強パターンを空白跨ぎで吸収しない）
    const d = '[0-9Oo〇lI|SsB]';
    const compactSeqRe = new RegExp(
      `${d}+(?:\\s*[-~〜～一_・·=]\\s*${d}+)+`,
      'g'
    );
    let m;
    while ((m = compactSeqRe.exec(norm)) !== null) {
      tryAddCandidate(m[0], m.index, m.index + m[0].length);
    }

    // 2. OCR で 1 桁ずつ空白が挟まった形式（例: "1 2 3 - 4 5 6"）を実数字限定で補完
    const spacedDigitSeqRe = /[0-9](?: [0-9])*(?:\s*[-~〜～一_・·=]\s*[0-9](?: [0-9])*)+/g;
    while ((m = spacedDigitSeqRe.exec(norm)) !== null) {
      tryAddCandidate(m[0], m.index, m.index + m[0].length);
    }

    return matches;
  }

  /**
   * テキストから強パターンの一致箇所（種別・開始/終了オフセット）をすべて抽出する。
   */
  function findStrongPatternMatches(text) {
    const norm = normalizeOcrText(text);
    if (!norm) return [];
    const primary = [
      ...findPostalMatches(norm),
      ...findPhoneMatches(norm),
      ...findEmailMatches(norm),
      ...findUrlMatches(norm)
    ];
    const numberSeqs = findNumberSeqMatches(norm, primary);
    return [...primary, ...numberSeqs];
  }

  /**
   * テキストから強パターン（郵便番号・電話・メール・URL）を検出して種別配列を返す。
   */
  function detectStrongPatterns(text) {
    const matches = findStrongPatternMatches(text);
    if (matches.length === 0) return [];
    const types = [];
    for (let i = 0; i < PATTERN_ORDER.length; i++) {
      const key = PATTERN_ORDER[i];
      if (matches.some((m) => m.type === key)) {
        types.push(key);
      }
    }
    return types;
  }

  function formatPatternLabel(types) {
    const unique = [];
    for (let i = 0; i < PATTERN_ORDER.length; i++) {
      const key = PATTERN_ORDER[i];
      if (types.includes(key) && PATTERN_LABELS[key]) {
        unique.push(PATTERN_LABELS[key]);
      }
    }
    return unique.length > 0 ? unique.join('・') : '候補';
  }

  function bboxToNormRect(bbox, imageWidth, imageHeight) {
    if (!bbox || typeof bbox !== 'object') return null;
    const iw = Number(imageWidth);
    const ih = Number(imageHeight);
    if (!Number.isFinite(iw) || !Number.isFinite(ih) || iw <= 0 || ih <= 0) return null;

    let x0;
    let y0;
    let x1;
    let y1;
    if (
      typeof bbox.x0 === 'number' &&
      typeof bbox.y0 === 'number' &&
      typeof bbox.x1 === 'number' &&
      typeof bbox.y1 === 'number'
    ) {
      x0 = bbox.x0;
      y0 = bbox.y0;
      x1 = bbox.x1;
      y1 = bbox.y1;
    } else if (
      typeof bbox.left === 'number' &&
      typeof bbox.top === 'number' &&
      typeof bbox.width === 'number' &&
      typeof bbox.height === 'number'
    ) {
      x0 = bbox.left;
      y0 = bbox.top;
      x1 = bbox.left + bbox.width;
      y1 = bbox.top + bbox.height;
    } else {
      return null;
    }

    if (!Number.isFinite(x0) || !Number.isFinite(y0) || !Number.isFinite(x1) || !Number.isFinite(y1)) {
      return null;
    }
    if (x1 <= x0 || y1 <= y0) return null;

    const nx0 = clamp01(x0 / iw);
    const ny0 = clamp01(y0 / ih);
    const nx1 = clamp01(x1 / iw);
    const ny1 = clamp01(y1 / ih);
    if (nx1 <= nx0 || ny1 <= ny0) return null;
    return { x: nx0, y: ny0, width: nx1 - nx0, height: ny1 - ny0 };
  }

  /**
   * 1 行分の words 配列を水平ギャップでカラム別の単語セグメント群へ分割する。
   * Tesseract がカラムを跨いだ横長な line.bbox を出力した場合でも、
   * 単語ボックス基準でカラム単位のコンパクトな矩形・テキストを再構築する。
   */
  function splitLineIntoWordSegments(rawLine, imageWidth, imageHeight) {
    if (!rawLine || !Array.isArray(rawLine.words) || rawLine.words.length === 0) {
      return null;
    }
    const validWords = [];
    for (let i = 0; i < rawLine.words.length; i++) {
      const w = rawLine.words[i];
      if (!w || typeof w !== 'object') continue;
      const normalizedText = normalizeOcrText(w.text || '');
      if (!normalizedText) continue;
      const rect = bboxToNormRect(w.bbox, imageWidth, imageHeight);
      if (!rect) continue;
      validWords.push({
        normalizedText,
        rect,
        confidence: typeof w.confidence === 'number' && Number.isFinite(w.confidence) ? w.confidence : 0
      });
    }
    if (validWords.length === 0) return null;

    validWords.sort((a, b) => a.rect.x - b.rect.x);

    const groups = [[validWords[0]]];
    for (let i = 1; i < validWords.length; i++) {
      const cur = validWords[i];
      const group = groups[groups.length - 1];
      const prev = group[group.length - 1];
      const gap = cur.rect.x - (prev.rect.x + prev.rect.width);
      const refH = Math.max(prev.rect.height, cur.rect.height, 0.012);
      const gapThreshold = Math.min(
        Math.max(refH * 1.8, WORD_SEGMENT_MIN_GAP_NORM),
        WORD_SEGMENT_MAX_GAP_NORM
      );
      if (gap > gapThreshold) {
        groups.push([cur]);
      } else {
        group.push(cur);
      }
    }

    const segments = [];
    for (let g = 0; g < groups.length; g++) {
      const grp = groups[g];
      let textAcc = '';
      let segRect = { ...grp[0].rect };
      let confSum = 0;
      const indexedWords = [];

      for (let w = 0; w < grp.length; w++) {
        const word = grp[w];
        if (w > 0) {
          textAcc += ' ';
        }
        const charStart = textAcc.length;
        textAcc += word.normalizedText;
        const charEnd = textAcc.length;
        segRect = unionRects(segRect, word.rect);
        confSum += word.confidence;
        indexedWords.push({
          normalizedText: word.normalizedText,
          rect: word.rect,
          charStart,
          charEnd
        });
      }

      segments.push({
        normalizedText: textAcc,
        rect: segRect,
        words: indexedWords,
        confidence: confSum / grp.length
      });
    }
    return segments;
  }

  /**
   * Tesseract.js v7 の blocks -> paragraphs -> lines（および後方互換 data.lines）から
   * 正規化座標付きのセグメント配列を抽出する。
   * line.words が存在する場合は単語ボックス基準でカラム別セグメントへ分割する。
   */
  function extractOcrLines(ocrData, imageWidth, imageHeight) {
    if (!ocrData || typeof ocrData !== 'object') return [];
    const rawLines = [];

    if (Array.isArray(ocrData.blocks) && ocrData.blocks.length > 0) {
      for (let b = 0; b < ocrData.blocks.length; b++) {
        const block = ocrData.blocks[b];
        const paragraphs = block && Array.isArray(block.paragraphs) ? block.paragraphs : [];
        for (let p = 0; p < paragraphs.length; p++) {
          const para = paragraphs[p];
          const lines = para && Array.isArray(para.lines) ? para.lines : [];
          for (let l = 0; l < lines.length; l++) {
            rawLines.push(lines[l]);
          }
        }
      }
    } else if (Array.isArray(ocrData.lines)) {
      for (let i = 0; i < ocrData.lines.length; i++) {
        rawLines.push(ocrData.lines[i]);
      }
    }

    const result = [];
    for (let i = 0; i < rawLines.length; i++) {
      const line = rawLines[i];
      if (!line || typeof line !== 'object') continue;
      const wordSegments = splitLineIntoWordSegments(line, imageWidth, imageHeight);
      if (wordSegments && wordSegments.length > 0) {
        for (let s = 0; s < wordSegments.length; s++) {
          const seg = wordSegments[s];
          result.push({
            index: result.length,
            normalizedText: seg.normalizedText,
            rect: seg.rect,
            words: seg.words,
            confidence: seg.confidence
          });
        }
        continue;
      }

      const normalizedText = normalizeOcrText(line.text || '');
      if (!normalizedText) continue;
      const rect = bboxToNormRect(line.bbox, imageWidth, imageHeight);
      if (!rect) continue;
      result.push({
        index: result.length,
        normalizedText,
        rect,
        words: null,
        confidence: typeof line.confidence === 'number' && Number.isFinite(line.confidence)
          ? line.confidence
          : 0
      });
    }
    return result;
  }

  /**
   * セグメント内の強パターン一致スパンに該当する単語群のみの結合矩形を返す。
   */
  function computeMatchedWordsRect(segment, matches) {
    if (!segment || !Array.isArray(segment.words) || segment.words.length === 0 || !Array.isArray(matches) || matches.length === 0) {
      return segment ? { ...segment.rect } : null;
    }
    let matchedRect = null;
    for (let w = 0; w < segment.words.length; w++) {
      const word = segment.words[w];
      let overlaps = false;
      for (let m = 0; m < matches.length; m++) {
        if (word.charStart < matches[m].end && word.charEnd > matches[m].start) {
          overlaps = true;
          break;
        }
      }
      if (overlaps) {
        matchedRect = matchedRect ? unionRects(matchedRect, word.rect) : { ...word.rect };
      }
    }
    return matchedRect || { ...segment.rect };
  }

  function unionRects(a, b) {
    const x1 = Math.min(a.x, b.x);
    const y1 = Math.min(a.y, b.y);
    const x2 = Math.max(a.x + a.width, b.x + b.width);
    const y2 = Math.max(a.y + a.height, b.y + b.height);
    return { x: x1, y: y1, width: x2 - x1, height: y2 - y1 };
  }

  function padRect(rect, padX, padY) {
    const x1 = clamp01(rect.x - padX);
    const y1 = clamp01(rect.y - padY);
    const x2 = clamp01(rect.x + rect.width + padX);
    const y2 = clamp01(rect.y + rect.height + padY);
    return { x: x1, y: y1, width: Math.max(0, x2 - x1), height: Math.max(0, y2 - y1) };
  }

  function rectsIntersect(a, b) {
    if (!a || !b) return false;
    return (
      a.x < b.x + b.width &&
      a.x + a.width > b.x &&
      a.y < b.y + b.height &&
      a.y + a.height > b.y
    );
  }

  function computeIntersectionArea(a, b) {
    if (!a || !b) return 0;
    const x1 = Math.max(a.x, b.x);
    const y1 = Math.max(a.y, b.y);
    const x2 = Math.min(a.x + a.width, b.x + b.width);
    const y2 = Math.min(a.y + a.height, b.y + b.height);
    if (x2 <= x1 || y2 <= y1) return 0;
    return (x2 - x1) * (y2 - y1);
  }

  /**
   * 郵便番号検出行の矩形を、同一行および上下最大 maxNeighborLines 行（既定 2 行）の
   * 水平方向に重なる近接テキスト行まで拡張し、氏名・住所クラスタを 1 タップで覆える矩形を生成する。
   * カラム越えを防ぐため、上下行はアンカーと水平重複する行のみに限定し、最大幅クランプを適用する。
   */
  function expandPostalLineRect(targetIndex, lines, maxNeighborLines, options) {
    const limit = typeof maxNeighborLines === 'number' && Number.isFinite(maxNeighborLines) && maxNeighborLines >= 0
      ? Math.floor(maxNeighborLines)
      : POSTAL_MAX_NEIGHBOR_LINES;
    const opts = options || {};
    const target = lines[targetIndex];
    if (!target) return null;

    const baseRect = opts.anchorRect ? { ...opts.anchorRect } : { ...target.rect };
    const configuredMaxWidth = typeof opts.maxWidthNorm === 'number' && Number.isFinite(opts.maxWidthNorm) && opts.maxWidthNorm > 0
      ? opts.maxWidthNorm
      : POSTAL_MAX_CLUSTER_WIDTH_NORM;
    const maxWidth = Math.max(baseRect.width, configuredMaxWidth);

    let clusterRect = { ...baseRect };
    const includedIndices = new Set([targetIndex]);

    const refH = Math.max(baseRect.height, 0.012);
    const sameRowGapMax = Math.min(refH * 1.5, POSTAL_SAME_ROW_MAX_GAP_NORM);
    const maxVerticalGap = Math.max(refH * 2.2, 0.035);
    const targetCenterY = baseRect.y + baseRect.height / 2;

    function overlapsHorizontally(a, b) {
      return a.x < b.x + b.width && a.x + a.width > b.x;
    }

    function horizontalGap(a, b) {
      if (overlapsHorizontally(a, b)) return 0;
      if (a.x + a.width <= b.x) return b.x - (a.x + a.width);
      return a.x - (b.x + b.width);
    }

    function canMergeIntoCluster(candRect) {
      const next = unionRects(clusterRect, candRect);
      return next.width <= maxWidth;
    }

    // 1a. 同一セグメント内の直近単語（例: 同一行内の「お届け先 山田太郎」＋「〒150-0001」）を取り込む
    // 浮動小数点誤差による再処理・無限ループを防ぐため、取り込み済み単語をインデックス Set で管理する
    if (Array.isArray(target.words) && target.words.length > 1) {
      const includedWordIndices = new Set();
      if (opts.anchorWordIndices && typeof opts.anchorWordIndices.forEach === 'function') {
        opts.anchorWordIndices.forEach((idx) => includedWordIndices.add(idx));
      }
      let changed = true;
      while (changed) {
        changed = false;
        for (let w = 0; w < target.words.length; w++) {
          if (includedWordIndices.has(w)) continue;
          const wr = target.words[w].rect;
          if (horizontalGap(wr, clusterRect) <= sameRowGapMax && canMergeIntoCluster(wr)) {
            clusterRect = unionRects(clusterRect, wr);
            includedWordIndices.add(w);
            changed = true;
          }
        }
      }
    }

    // 1b. 同一行上に分割検出された直近の隣接セグメントを取り込む（カラム間の余白は越えない）
    for (let i = 0; i < lines.length; i++) {
      if (i === targetIndex) continue;
      const r = lines[i].rect;
      const overlapY = Math.min(baseRect.y + baseRect.height, r.y + r.height) - Math.max(baseRect.y, r.y);
      const minH = Math.min(baseRect.height, r.height);
      if (
        minH > 0 &&
        overlapY >= minH * 0.5 &&
        horizontalGap(r, baseRect) <= sameRowGapMax &&
        canMergeIntoCluster(r)
      ) {
        clusterRect = unionRects(clusterRect, r);
        includedIndices.add(i);
      }
    }

    // 上下行の水平重複判定は同一行アンカーに対して固定し、連鎖拡大（別カラムへの飛び火）を防ぐ
    const anchorRect = { ...clusterRect };

    // 2. 上方向: アンカーと水平方向に重なる近い行から最大 limit 行まで
    const above = [];
    const below = [];
    for (let i = 0; i < lines.length; i++) {
      if (includedIndices.has(i)) continue;
      const r = lines[i].rect;
      const cy = r.y + r.height / 2;
      if (cy < targetCenterY) {
        above.push({ idx: i, rect: r, bottom: r.y + r.height });
      } else {
        below.push({ idx: i, rect: r, top: r.y });
      }
    }

    above.sort((a, b) => b.bottom - a.bottom);
    let curTop = clusterRect.y;
    let addedAbove = 0;
    for (let i = 0; i < above.length && addedAbove < limit; i++) {
      const item = above[i];
      if (!overlapsHorizontally(item.rect, anchorRect)) continue;
      const gap = curTop - item.bottom;
      if (gap < -refH * 0.6) continue;
      if (gap > maxVerticalGap) break;
      if (!canMergeIntoCluster(item.rect)) continue;
      clusterRect = unionRects(clusterRect, item.rect);
      curTop = Math.min(curTop, item.rect.y);
      includedIndices.add(item.idx);
      addedAbove += 1;
    }

    // 3. 下方向: アンカーと水平方向に重なる近い行から最大 limit 行まで
    below.sort((a, b) => a.top - b.top);
    let curBottom = clusterRect.y + clusterRect.height;
    let addedBelow = 0;
    for (let i = 0; i < below.length && addedBelow < limit; i++) {
      const item = below[i];
      if (!overlapsHorizontally(item.rect, anchorRect)) continue;
      const gap = item.top - curBottom;
      if (gap < -refH * 0.6) continue;
      if (gap > maxVerticalGap) break;
      if (!canMergeIntoCluster(item.rect)) continue;
      clusterRect = unionRects(clusterRect, item.rect);
      curBottom = Math.max(curBottom, item.rect.y + item.rect.height);
      includedIndices.add(item.idx);
      addedBelow += 1;
    }

    // 最終安全クランプ: 万一 maxWidth を超過している場合はアンカー基準で幅を制限
    if (clusterRect.width > maxWidth) {
      const targetCenterX = baseRect.x + baseRect.width / 2;
      let clampedX = clamp01(targetCenterX - maxWidth / 2);
      if (clampedX > baseRect.x) clampedX = baseRect.x;
      if (clampedX + maxWidth < baseRect.x + baseRect.width) {
        clampedX = clamp01(baseRect.x + baseRect.width - maxWidth);
      }
      const clampedX2 = clamp01(clampedX + maxWidth);
      clusterRect = {
        x: clampedX,
        y: clusterRect.y,
        width: Math.max(0, clampedX2 - clampedX),
        height: clusterRect.height
      };
    }

    return {
      rect: clusterRect,
      includedIndices,
      expanded: includedIndices.size > 1 || clusterRect.width > baseRect.width + 1e-6
    };
  }

  /**
   * OCR 結果から個人情報候補（強候補 + 弱候補）を構築する。
   * 返却オブジェクトには OCR テキスト本文を含めず、座標・種別・ラベルのみを保持する。
   */
  function detectPiiCandidates(ocrData, imageWidth, imageHeight, options) {
    const opts = options || {};
    const maxNeighborLines = typeof opts.postalMaxNeighborLines === 'number'
      ? opts.postalMaxNeighborLines
      : POSTAL_MAX_NEIGHBOR_LINES;
    const postalMaxWidthNorm = typeof opts.postalMaxWidthNorm === 'number'
      ? opts.postalMaxWidthNorm
      : POSTAL_MAX_CLUSTER_WIDTH_NORM;
    const pad = typeof opts.paddingNorm === 'number' && opts.paddingNorm >= 0
      ? opts.paddingNorm
      : CANDIDATE_PADDING_NORM;

    const lines = extractOcrLines(ocrData, imageWidth, imageHeight);
    const strongRaw = [];
    const consumedLineIndices = new Set();

    for (let i = 0; i < lines.length; i++) {
      const matches = findStrongPatternMatches(lines[i].normalizedText);
      if (matches.length === 0) continue;

      const postalMatches = matches.filter((m) => m.type === 'postal');
      if (postalMatches.length > 0) {
        const postalAnchor = computeMatchedWordsRect(lines[i], postalMatches);
        const anchorWordIndices = new Set();
        if (Array.isArray(lines[i].words)) {
          for (let w = 0; w < lines[i].words.length; w++) {
            const word = lines[i].words[w];
            if (postalMatches.some((m) => word.charStart < m.end && word.charEnd > m.start)) {
              anchorWordIndices.add(w);
            }
          }
        }
        const exp = expandPostalLineRect(i, lines, maxNeighborLines, {
          maxWidthNorm: postalMaxWidthNorm,
          anchorRect: postalAnchor,
          anchorWordIndices
        });
        const postalRect = exp ? exp.rect : postalAnchor;
        const expanded = exp ? exp.expanded : false;
        if (exp) {
          exp.includedIndices.forEach((idx) => consumedLineIndices.add(idx));
        }
        strongRaw.push({
          types: ['postal'],
          rect: padRect(postalRect, pad, pad),
          expanded
        });
      }

      // 郵便番号以外の強パターン（電話・メール・URL）は独立した強候補として追加
      // （郵便番号クラスタと重なる場合は後段統合で 1 件化され、重ならない場合は欠落せず残る）
      for (let p = 0; p < PATTERN_ORDER.length; p++) {
        const type = PATTERN_ORDER[p];
        if (type === 'postal') continue;
        const typeMatches = matches.filter((m) => m.type === type);
        if (typeMatches.length === 0) continue;
        const otherRect = computeMatchedWordsRect(lines[i], typeMatches);
        strongRaw.push({
          types: [type],
          rect: padRect(otherRect, pad, pad),
          expanded: false
        });
      }

      if (postalMatches.length === 0) {
        const allMatchedRect = computeMatchedWordsRect(lines[i], matches);
        const segArea = lines[i].rect.width * lines[i].rect.height;
        const matchArea = allMatchedRect.width * allMatchedRect.height;
        if (segArea <= 0 || matchArea / segArea >= 0.7) {
          consumedLineIndices.add(i);
        }
      }
    }

    // 重複する強候補（例: 郵便番号クラスタが隣接行の電話等を包含した場合）を統合
    const strongMerged = [];
    for (let i = 0; i < strongRaw.length; i++) {
      const cur = strongRaw[i];
      let merged = false;
      for (let j = 0; j < strongMerged.length; j++) {
        const prev = strongMerged[j];
        if (!rectsIntersect(cur.rect, prev.rect)) continue;
        const inter = computeIntersectionArea(cur.rect, prev.rect);
        const minArea = Math.min(
          cur.rect.width * cur.rect.height,
          prev.rect.width * prev.rect.height
        );
        if (minArea > 0 && inter / minArea >= 0.5) {
          prev.rect = unionRects(prev.rect, cur.rect);
          prev.expanded = prev.expanded || cur.expanded;
          for (let t = 0; t < cur.types.length; t++) {
            if (!prev.types.includes(cur.types[t])) {
              prev.types.push(cur.types[t]);
            }
          }
          merged = true;
          break;
        }
      }
      if (!merged) {
        strongMerged.push({
          types: cur.types.slice(),
          rect: { ...cur.rect },
          expanded: cur.expanded
        });
      }
    }

    const candidates = [];
    for (let i = 0; i < strongMerged.length; i++) {
      const item = strongMerged[i];
      candidates.push({
        id: `strong-${i + 1}`,
        kind: 'strong',
        types: item.types,
        label: formatPatternLabel(item.types),
        rect: item.rect,
        expanded: item.expanded
      });
    }

    let weakCount = 0;
    function pushWeakRect(rawRect) {
      const padded = padRect(rawRect, pad * 0.5, pad * 0.5);
      const area = padded.width * padded.height;
      if (area <= 0) return;
      for (let s = 0; s < strongMerged.length; s++) {
        if (computeIntersectionArea(padded, strongMerged[s].rect) / area >= 0.7) {
          return;
        }
      }
      weakCount += 1;
      candidates.push({
        id: `weak-${weakCount}`,
        kind: 'weak',
        types: ['text'],
        label: '文字',
        rect: padded,
        expanded: false
      });
    }

    for (let i = 0; i < lines.length; i++) {
      if (consumedLineIndices.has(i)) continue;
      // 1 文字のみの記号ノイズ等は弱候補から除外
      const compact = lines[i].normalizedText.replace(/\s+/g, '');
      if (compact.length < 2) continue;

      // 横長すぎるセグメントは単語単位へ分解して帯状表示を防ぐ
      if (
        lines[i].rect.width > WEAK_MAX_SEGMENT_WIDTH_NORM &&
        Array.isArray(lines[i].words) &&
        lines[i].words.length > 1
      ) {
        for (let w = 0; w < lines[i].words.length; w++) {
          const wordCompact = lines[i].words[w].normalizedText.replace(/\s+/g, '');
          if (wordCompact.length < 2) continue;
          pushWeakRect(lines[i].words[w].rect);
        }
      } else {
        pushWeakRect(lines[i].rect);
      }
    }

    return {
      candidates,
      strongCount: strongMerged.length,
      weakCount,
      lineCount: lines.length
    };
  }

  /**
   * 複数パス（通常画像・反転画像・ヘッダー拡大など）の検出結果を統合し、
   * 重複する強候補・弱候補をマージして単一の候補一覧を返す。
   */
  function mergePiiCandidateResults(resultList, options) {
    const opts = options || {};
    const postalMaxWidthNorm = typeof opts.postalMaxWidthNorm === 'number' && opts.postalMaxWidthNorm > 0
      ? opts.postalMaxWidthNorm
      : POSTAL_MAX_CLUSTER_WIDTH_NORM;
    const list = Array.isArray(resultList) ? resultList : [];
    const strongMerged = [];
    const weakPool = [];
    let totalLineCount = 0;

    for (let r = 0; r < list.length; r++) {
      const res = list[r];
      if (!res || !Array.isArray(res.candidates)) continue;
      totalLineCount += typeof res.lineCount === 'number' ? res.lineCount : 0;

      for (let i = 0; i < res.candidates.length; i++) {
        const cand = res.candidates[i];
        if (!cand || !cand.rect) continue;

        if (cand.kind === 'strong') {
          let merged = false;
          for (let j = 0; j < strongMerged.length; j++) {
            const prev = strongMerged[j];
            if (!rectsIntersect(cand.rect, prev.rect)) continue;
            const inter = computeIntersectionArea(cand.rect, prev.rect);
            const minArea = Math.min(
              cand.rect.width * cand.rect.height,
              prev.rect.width * prev.rect.height
            );
            if (minArea > 0 && inter / minArea >= 0.5) {
              const combined = unionRects(prev.rect, cand.rect);
              const maxAllowedWidth = Math.max(prev.rect.width, cand.rect.width, postalMaxWidthNorm);
              if (combined.width <= maxAllowedWidth) {
                prev.rect = combined;
                prev.expanded = prev.expanded || Boolean(cand.expanded);
                const types = Array.isArray(cand.types) ? cand.types : [];
                for (let t = 0; t < types.length; t++) {
                  if (!prev.types.includes(types[t])) {
                    prev.types.push(types[t]);
                  }
                }
                merged = true;
                break;
              }
            }
          }
          if (!merged) {
            strongMerged.push({
              types: Array.isArray(cand.types) ? cand.types.slice() : [],
              rect: { ...cand.rect },
              expanded: Boolean(cand.expanded)
            });
          }
        } else if (cand.kind === 'weak') {
          weakPool.push({ ...cand.rect });
        }
      }
    }

    const candidates = [];
    for (let i = 0; i < strongMerged.length; i++) {
      const item = strongMerged[i];
      candidates.push({
        id: `strong-${i + 1}`,
        kind: 'strong',
        types: item.types,
        label: formatPatternLabel(item.types),
        rect: item.rect,
        expanded: item.expanded
      });
    }

    const weakKept = [];
    for (let i = 0; i < weakPool.length; i++) {
      const rect = weakPool[i];
      const area = rect.width * rect.height;
      if (area <= 0) continue;

      let coveredByStrong = false;
      for (let s = 0; s < strongMerged.length; s++) {
        if (computeIntersectionArea(rect, strongMerged[s].rect) / area >= 0.7) {
          coveredByStrong = true;
          break;
        }
      }
      if (coveredByStrong) continue;

      let dupWeak = false;
      for (let w = 0; w < weakKept.length; w++) {
        const prev = weakKept[w];
        const minArea = Math.min(area, prev.width * prev.height);
        if (minArea > 0 && computeIntersectionArea(rect, prev) / minArea >= 0.5) {
          dupWeak = true;
          break;
        }
      }
      if (dupWeak) continue;

      weakKept.push(rect);
      candidates.push({
        id: `weak-${weakKept.length}`,
        kind: 'weak',
        types: ['text'],
        label: '文字',
        rect,
        expanded: false
      });
    }

    return {
      candidates,
      strongCount: strongMerged.length,
      weakCount: weakKept.length,
      lineCount: totalLineCount
    };
  }

  function pointInRect(x, y, rect) {
    return (
      x >= rect.x &&
      x <= rect.x + rect.width &&
      y >= rect.y &&
      y <= rect.y + rect.height
    );
  }

  /**
   * 候補矩形が既存の「隠す」矩形群によって十分覆われているかを判定する。
   * Undo / Redo / 全解除および手動ドラッグマスクと自動整合する。
   */
  function isCandidateCoveredByRects(candidate, rects, threshold) {
    if (!candidate || !candidate.rect || !Array.isArray(rects) || rects.length === 0) {
      return false;
    }
    const ratioThreshold = typeof threshold === 'number' && Number.isFinite(threshold)
      ? threshold
      : COVERAGE_RATIO_THRESHOLD;
    const cRect = candidate.rect;
    const cArea = cRect.width * cRect.height;
    if (cArea <= 0) return false;

    for (let i = 0; i < rects.length; i++) {
      const r = rects[i];
      if (!r) continue;
      const inter = computeIntersectionArea(cRect, r);
      if (inter / cArea >= ratioThreshold) {
        return true;
      }
    }

    // 複数矩形の連結で覆われた場合も 5 点サンプル（中心 + 内側 4 隅）で判定
    const insetX = cRect.width * 0.12;
    const insetY = cRect.height * 0.12;
    const points = [
      { x: cRect.x + cRect.width / 2, y: cRect.y + cRect.height / 2 },
      { x: cRect.x + insetX, y: cRect.y + insetY },
      { x: cRect.x + cRect.width - insetX, y: cRect.y + insetY },
      { x: cRect.x + insetX, y: cRect.y + cRect.height - insetY },
      { x: cRect.x + cRect.width - insetX, y: cRect.y + cRect.height - insetY }
    ];
    for (let p = 0; p < points.length; p++) {
      let covered = false;
      for (let i = 0; i < rects.length; i++) {
        if (rects[i] && pointInRect(points[p].x, points[p].y, rects[i])) {
          covered = true;
          break;
        }
      }
      if (!covered) return false;
    }
    return true;
  }

  /**
   * 始点と終点が X・Y 両軸とも極小移動である場合のみタップと判定する。
   * 細長いドラッグ（片軸だけ極小）を誤ってタップ扱いしないための境界判定。
   */
  function isTapGesture(start, end, maxDeltaNorm) {
    if (!start || !end) return false;
    if (
      typeof start.x !== 'number' || !Number.isFinite(start.x) ||
      typeof start.y !== 'number' || !Number.isFinite(start.y) ||
      typeof end.x !== 'number' || !Number.isFinite(end.x) ||
      typeof end.y !== 'number' || !Number.isFinite(end.y)
    ) {
      return false;
    }
    const threshold = typeof maxDeltaNorm === 'number' && Number.isFinite(maxDeltaNorm) && maxDeltaNorm >= 0
      ? maxDeltaNorm
      : DEFAULT_MAX_TAP_DELTA_NORM;
    return Math.abs(end.x - start.x) < threshold && Math.abs(end.y - start.y) < threshold;
  }

  /**
   * タップ座標 (正規化 0..1) に該当する候補を返す。
   * 強候補を優先し、同優先度内では面積の小さい候補を優先する。
   */
  function hitTestCandidate(normX, normY, candidates, options) {
    if (!Array.isArray(candidates) || candidates.length === 0) return null;
    if (typeof normX !== 'number' || typeof normY !== 'number' || !Number.isFinite(normX) || !Number.isFinite(normY)) {
      return null;
    }
    const opts = options || {};
    const includeWeak = Boolean(opts.includeWeak);
    const hits = [];

    for (let i = 0; i < candidates.length; i++) {
      const c = candidates[i];
      if (!c || !c.rect) continue;
      if (c.kind === 'weak' && !includeWeak) continue;
      if (pointInRect(normX, normY, c.rect)) {
        hits.push(c);
      }
    }
    if (hits.length === 0) return null;

    hits.sort((a, b) => {
      if (a.kind !== b.kind) {
        return a.kind === 'strong' ? -1 : 1;
      }
      const areaA = a.rect.width * a.rect.height;
      const areaB = b.rect.width * b.rect.height;
      return areaA - areaB;
    });
    return hits[0];
  }

  /**
   * 「見せる」矩形のいずれかと交差する強候補一覧を返す。
   */
  function findStrongCandidatesInRevealRects(candidates, revealRects) {
    if (!Array.isArray(candidates) || !Array.isArray(revealRects) || revealRects.length === 0) {
      return [];
    }
    const hits = [];
    for (let i = 0; i < candidates.length; i++) {
      const c = candidates[i];
      if (!c || c.kind !== 'strong' || !c.rect) continue;
      for (let j = 0; j < revealRects.length; j++) {
        if (rectsIntersect(c.rect, revealRects[j])) {
          hits.push(c);
          break;
        }
      }
    }
    return hits;
  }

  return {
    TESSERACT_VERSION,
    TESSERACT_CDN_URL,
    TESSERACT_CDN_INTEGRITY,
    TESSERACT_LANG,
    POSTAL_MAX_NEIGHBOR_LINES,
    POSTAL_MAX_CLUSTER_WIDTH_NORM,
    DEFAULT_MAX_TAP_DELTA_NORM,
    PATTERN_LABELS,
    normalizeOcrText,
    detectStrongPatterns,
    extractOcrLines,
    expandPostalLineRect,
    detectPiiCandidates,
    mergePiiCandidateResults,
    rectsIntersect,
    isCandidateCoveredByRects,
    isTapGesture,
    hitTestCandidate,
    findStrongCandidatesInRevealRects
  };
});

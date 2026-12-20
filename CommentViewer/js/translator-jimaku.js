// ========================================================
// 外国語→日本語変換パイプライン ＆ 音声認識字幕ちゃん連動 (js/translator-jimaku.js)
// ========================================================
'use strict';


/* ========================================================
 * STEP 1: コメント取得後の日本語変換パイプライン
 * （ここで外国語コメントを確実に日本語へ変換してから、ビュワー表示とVOICEVOX読み上げの両方に流す）
 * ======================================================== */

// 翻訳結果キャッシュ（同じ英文・テスト文面でのAPI連打や429レート制限を防止）
const translationMemoryCache = new Map();
const TRANSLATION_CACHE_MAX = 200;
let browserGtxCooldownUntil = 0;

// Chrome内蔵オンデバイス翻訳 (window.Translator / window.LanguageDetector) インスタンスキャッシュ
const chromeTranslatorCache = new Map();
let chromeLanguageDetectorPromise = null;

// OBS WebSocket 経由で本物の Google Chrome (jimakuChan-auto-lang 拡張) に Chrome内蔵翻訳を代行してもらうリクエスト管理
const pendingChromeBridgeTranslations = new Map();

// 翻訳ヘルス可視化 (Issue #38)
// 多段フォールバックは全段が劣化しても静かに辞書変換へ落ちるため、配信中に
// 「翻訳経路が死んでいる」ことに気づけない。ステージ別の成功と全段失敗の連続を数え、
// 全段失敗が閾値回数続いたら HUD の翻訳ドットを赤 (.dot.err) にして知らせる。
// 実ステージのいずれかが成功すれば復旧する。キャッシュ／スラング辞書のヒットは
// ライブ経路の健全性とは無関係なので数えない。
const TRANSLATE_DEGRADED_THRESHOLD = 3;
const TRANSLATE_STAGE_LABELS = {
  chrome: 'Chrome内蔵',
  bridge: 'Chrome拡張ブリッジ',
  google: 'Google翻訳',
  server: 'サーバー',
  mymemory: 'MyMemory'
};
const translationHealth = {
  consecutiveFailures: 0,
  degraded: false,
  stageSuccessCounts: {}
};

function noteTranslationStageSuccess(stage) {
  translationHealth.stageSuccessCounts[stage] = (translationHealth.stageSuccessCounts[stage] || 0) + 1;
  translationHealth.consecutiveFailures = 0;
  if (dotTranslate) {
    dotTranslate.title = `翻訳: 正常 (${TRANSLATE_STAGE_LABELS[stage] || stage})`;
  }
  if (translationHealth.degraded) {
    translationHealth.degraded = false;
    if (dotTranslate) dotTranslate.className = 'dot ok';
    setLog(`🌐 翻訳が復旧しました (${TRANSLATE_STAGE_LABELS[stage] || stage})`);
  }
}

function noteTranslationFailure() {
  translationHealth.consecutiveFailures += 1;
  if (dotTranslate) {
    dotTranslate.title = `翻訳: 全ステージ失敗が${translationHealth.consecutiveFailures}回連続しています`;
  }
  if (!translationHealth.degraded && translationHealth.consecutiveFailures >= TRANSLATE_DEGRADED_THRESHOLD) {
    translationHealth.degraded = true;
    setLog('⚠️ 翻訳の全ステージが連続で失敗しています');
  }
  // 劣化中は、最終フォールバック側が付けた ok/warn を赤で上書きし続ける
  // （実ステージが成功して noteTranslationStageSuccess() が呼ばれるまで赤を維持する）
  if (translationHealth.degraded && dotTranslate) {
    dotTranslate.className = 'dot err';
  }
  if (translationHealth.degraded && typeof updateViewerStatus === 'function') {
    updateViewerStatus({ translate: 'err' });
  }
}

function saveTranslationCache(rawKey, resultObj) {
  if (!rawKey || !resultObj) return;
  if (translationMemoryCache.has(rawKey)) {
    translationMemoryCache.delete(rawKey);
  }
  translationMemoryCache.set(rawKey, resultObj);
  if (translationMemoryCache.size > TRANSLATION_CACHE_MAX) {
    const oldestKey = translationMemoryCache.keys().next().value;
    translationMemoryCache.delete(oldestKey);
  }
}

const JP_KANA_REGEX = /[\u3041-\u3096\u309D-\u309F\u30A1-\u30FA\u30FD-\u30FF\uFF66-\uFF9D]/;
const KANJI_REGEX = /[\u4E00-\u9FFF]/;
const CHINESE_MARKER_REGEX = /[你您们这吗么谁谢请欢爱听说话语读时间个为对错还进过问题觉见开关门长电脑网书乐戏给让样东经现认识发实该无动两妳們這嗎麼沒說對聽歡樣覺喔啦吧啊呢很]/;
const CHINESE_LONG_KANJI_REGEX = /[\u4E00-\u9FFF]{10,}/;
const NON_CJK_FOREIGN_SCRIPT_REGEX = /[\uAC00-\uD7AF\u1100-\u11FF\u0400-\u04FF\u0600-\u06FF\u0E00-\u0E7F\u0900-\u097F]/;
const LATIN_FOREIGN_REGEX = /[A-Za-z\u00C0-\u024F\u0370-\u03FF]/;

function stripUrlsForLanguageDetection(text) {
  return text.replace(/https?:\/\/\S+/gi, '');
}

function cleanTextForLanguageDetection(textWithoutUrls) {
  return textWithoutUrls.replace(
    /[0-9０-９\s!-/:-@\[-`{-~\u2026\u3000-\u3004\u3006-\u303F\uFF01-\uFF0F\uFF1A-\uFF20\uFF3B-\uFF40\uFF5B-\uFF65・ーｗＷwW８8]+/g,
    ''
  );
}

function isLikelyChineseText(text) {
  if (typeof text !== 'string' || !text) return false;
  const noUrl = stripUrlsForLanguageDetection(text);
  if (JP_KANA_REGEX.test(noUrl)) return false;
  const cleaned = cleanTextForLanguageDetection(noUrl);
  if (!cleaned || !KANJI_REGEX.test(cleaned)) return false;
  return CHINESE_MARKER_REGEX.test(cleaned) || CHINESE_LONG_KANJI_REGEX.test(cleaned);
}

function inferForeignLanguageFromText(text) {
  if (typeof text !== 'string' || !text) return 'EN';
  const noUrl = stripUrlsForLanguageDetection(text);
  if (/[\uAC00-\uD7AF\u1100-\u11FF]/.test(noUrl)) return 'KO';
  if (/[\u0400-\u04FF]/.test(noUrl)) return 'RU';
  if (/[\u0600-\u06FF]/.test(noUrl)) return 'AR';
  if (/[\u0E00-\u0E7F]/.test(noUrl)) return 'TH';
  if (/[\u0900-\u097F]/.test(noUrl)) return 'HI';
  if (isLikelyChineseText(noUrl)) return 'ZH-CN';
  const low = ` ${noUrl.toLowerCase()} `;
  if (/[àâçéèêëîïôùûüœ]/.test(low) || /\b(tu|vous|suis|est|combien|merci|bonjour|depuis)\b/.test(low)) return 'FR';
  if (/[ñ¿¡]/.test(low) || /\b(hola|gracias|cómo|estas|muy)\b/.test(low)) return 'ES';
  if (/[äöüß]/.test(low) || /\b(ich|nicht|danke|gut)\b/.test(low)) return 'DE';
  if (/[ãõ]/.test(low) || /\b(obrigado|muito|bom)\b/.test(low)) return 'PT';
  return 'EN';
}

/* ========================================================
 * ステージ0-A: ローカル Chrome 内蔵 (高速・無料・オンデバイス) 翻訳 API
 * CommentViewer 自体を Chrome で開いている場合は直接 window.Translator を使用
 * ======================================================== */
async function detectLangWithChromeBuiltIn(text, fallbackLang = 'en') {
  try {
    const DetectorAPI = window.LanguageDetector ||
      (window.ai && window.ai.languageDetector) ||
      (window.translation && window.translation.createDetector ? { create: window.translation.createDetector.bind(window.translation) } : null);
    if (!DetectorAPI || typeof DetectorAPI.create !== 'function') {
      return fallbackLang.toLowerCase();
    }
    if (!chromeLanguageDetectorPromise) {
      chromeLanguageDetectorPromise = DetectorAPI.create().catch(() => null);
    }
    const detector = await chromeLanguageDetectorPromise;
    if (!detector || typeof detector.detect !== 'function') {
      return fallbackLang.toLowerCase();
    }
    const results = await detector.detect(text);
    if (Array.isArray(results) && results.length > 0 && results[0].detectedLanguage) {
      const top = String(results[0].detectedLanguage).trim().toLowerCase();
      if (top && top !== 'und' && top !== 'ja') {
        return top;
      }
    }
  } catch (e) {}
  return fallbackLang.toLowerCase();
}

async function translateWithChromeBuiltIn(text, hintLang = 'EN') {
  const TranslatorAPI = window.Translator ||
    (window.ai && window.ai.translator) ||
    (window.translation && window.translation.createTranslator ? { create: window.translation.createTranslator.bind(window.translation) } : null);

  if (!TranslatorAPI || typeof TranslatorAPI.create !== 'function') {
    return null;
  }

  const detectedCode = await detectLangWithChromeBuiltIn(text, hintLang);
  const sourceLanguage = detectedCode === 'zh-cn' || detectedCode === 'zh' ? 'zh' : detectedCode.split('-')[0];
  if (!sourceLanguage || sourceLanguage === 'ja') return null;

  const pairKey = `${sourceLanguage}->ja`;
  try {
    if (typeof TranslatorAPI.availability === 'function') {
      const avail = await TranslatorAPI.availability({ sourceLanguage, targetLanguage: 'ja' });
      if (avail === 'unavailable' || avail === 'no') {
        return null;
      }
    }
    if (!chromeTranslatorCache.has(pairKey)) {
      const p = TranslatorAPI.create({ sourceLanguage, targetLanguage: 'ja' }).catch((err) => {
        chromeTranslatorCache.delete(pairKey);
        throw err;
      });
      chromeTranslatorCache.set(pairKey, p);
    }
    const translator = await chromeTranslatorCache.get(pairKey);
    if (!translator || typeof translator.translate !== 'function') {
      return null;
    }
    const translated = (await translator.translate(text) || '').trim();
    return {
      translated,
      detectedLang: (detectedCode.startsWith('zh') ? 'ZH-CN' : sourceLanguage).toUpperCase()
    };
  } catch (e) {
    chromeTranslatorCache.delete(pairKey);
    return null;
  }
}

/* ========================================================
 * ステージ0-B: OBS WebSocket 経由で Chrome拡張 (jimakuChan-auto-lang) の
 * Chrome内蔵翻訳を呼び出すブリッジ関数（OBSブラウザソース CEF 用）
 * ======================================================== */
function translateViaChromeExtensionBridge(text, hintLang = 'EN', timeoutMs = 1500) {
  if (typeof VIEWER_MODE !== 'undefined' && !VIEWER_MODE.allowChromeTranslateBridge) {
    return Promise.resolve(null);
  }
  if (!isJimakuObsConnected()) {
    return Promise.resolve(null);
  }
  const reqId = `tr-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;

  return new Promise((resolve) => {
    const timer = setTimeout(() => {
      pendingChromeBridgeTranslations.delete(reqId);
      resolve(null);
    }, timeoutMs);

    pendingChromeBridgeTranslations.set(reqId, { resolve, timer });

    sendJimakuBroadcastCustomEvent({
      realm: 'obs-chrome-translate-v1',
      type: 'CHROME_TRANSLATE_REQ',
      reqId,
      text,
      hintLang
    }, { timeoutMs }).catch(() => {
      clearTimeout(timer);
      pendingChromeBridgeTranslations.delete(reqId);
      resolve(null);
    });
  });
}

// 短い英語チャット・配信スラングの即時変換辞書（Google翻訳がそのまま英語で返しがちな語句を確実に日本語化）
const CHAT_SLANG_MAP = {
  'hi': 'やあ！',
  'hey': 'やあ！',
  'hello': 'こんにちは！',
  'yo': 'よっ！',
  'sup': 'どうも！',
  'good morning': 'おはようございます！',
  'gm': 'おはよう！',
  'good evening': 'こんばんは！',
  'good night': 'おやすみなさい！',
  'gn': 'おやすみ！',
  'gg': 'グッドゲーム！',
  'ggs': 'グッドゲーム！',
  'good game': 'グッドゲーム！',
  'wp': 'ナイスプレイ！',
  'well played': 'ナイスプレイ！',
  'ggwp': 'グッドゲーム、ナイスプレイ！',
  'nt': 'ナイストライ！',
  'nice try': 'ナイストライ！',
  'glhf': 'グッドラック、楽しんで！',
  'gl': 'グッドラック！',
  'hf': '楽しんで！',
  'nice': 'ナイス！',
  'nice play': 'ナイスプレイ！',
  'cool': 'かっこいい！',
  'awesome': '最高！',
  'amazing': 'すごい！',
  'insane': 'やばすぎる！',
  'lets go': 'いくぞ！',
  "let's go": 'いくぞ！',
  'lets gooo': 'いくぞー！',
  'lol': '笑',
  'lmao': '爆笑',
  'rofl': '大爆笑',
  'haha': 'あはは',
  'hahaha': 'あはは！',
  'omg': 'なんてこった！',
  'wtf': 'なんてこった！',
  'wow': 'わお！',
  'yay': 'やったー！',
  'hype': '盛り上がる！',
  'pog': 'すごい！',
  'poggers': 'すごすぎる！',
  'clutch': 'クラッチ！神プレイ！',
  'ez': 'イージー！楽勝！',
  'rip': 'ご愁傷さま…',
  'oof': 'うわぁ…',
  'brb': 'すぐ戻ります',
  'afk': '離席中',
  'wb': 'おかえりなさい！',
  'welcome back': 'おかえりなさい！',
  'ty': 'ありがとう！',
  'thx': 'ありがとう！',
  'thanks': 'ありがとう！',
  'thank you': 'ありがとうございます！',
  'tysm': '本当にありがとう！',
  'np': 'どういたしまして！',
  'no problem': '問題ないよ！',
  'yes': 'はい！',
  'yep': 'うん！',
  'yeah': 'そうそう！',
  'no': 'いいえ',
  'nope': 'いや、違うよ',
  'ok': 'オーケー！',
  'okay': 'オーケー！',
  'test': 'テストです',
  'testing': 'テスト中です',
  'first': '1コメ！',
  'bye': 'バイバイ！',
  'cya': 'またね！',
  'see ya': 'またね！',
  'see you': 'またね！',
  'love it': '大好き！',
  'so good': 'めっちゃ良い！',
  'good job': 'グッジョブ！',
  'gj': 'グッジョブ！'
};

// 頻出英単語のカタカナフォールバック辞書（万が一翻訳後に英単語が残った場合のVOICEVOX英語読み防止）
const EN_WORD_KATAKANA = {
  'hello': 'ハロー',
  'from': 'フロム',
  'california': 'カリフォルニア',
  'your': 'あなたの',
  'keyboard': 'キーボード',
  'chord': 'コード',
  'playing': '演奏',
  'sounds': 'サウンド',
  'amazing': '素晴らしい',
  'stream': '配信',
  'music': 'ミュージック',
  'game': 'ゲーム',
  'splatoon': 'スプラトゥーン',
  'minecraft': 'マインクラフト',
  'dungeons': 'ダンジョンズ',
  'nice': 'ナイス',
  'good': 'グッド',
  'great': 'グレート',
  'super': 'スーパー',
  'thank': 'サンキュー',
  'thanks': 'サンクス',
  'you': 'ユー',
  'very': 'ベリー',
  'much': 'マッチ',
  'love': 'ラブ',
  'like': 'ライク',
  'watch': 'ウォッチ',
  'watching': '視聴中',
  'follow': 'フォロー',
  'followed': 'フォローしました',
  'sub': 'サブスク',
  'subscribed': 'サブスクしました',
  'raid': 'レイド',
  'cheer': 'チアー',
  'bits': 'ビッツ',
  'usa': 'アメリカ',
  'japan': 'ジャパン',
  'japanese': '日本語',
  'english': '英語'
};

function needsJapaneseTranslation(text) {
  if (typeof text !== 'string' || !text) return false;
  const noUrl = stripUrlsForLanguageDetection(text);
  const cleaned = cleanTextForLanguageDetection(noUrl);
  if (!cleaned) return false;

  // ひらがな・カタカナ（半角含む）を含む文は日本語として扱う（英単語・ブランド名の文字数で覆らない）
  if (JP_KANA_REGEX.test(noUrl)) {
    return false;
  }

  // ハングル・キリル・アラビア・タイ・デーヴァナーガリー等の明確な外国語文字を含む場合は翻訳
  if (NON_CJK_FOREIGN_SCRIPT_REGEX.test(cleaned)) {
    return true;
  }

  // かな無しの漢字を含む文は、中国語の積極的証拠（固有字マーカーまたは10文字以上の漢字連続）がある場合のみ翻訳
  if (KANJI_REGEX.test(cleaned)) {
    return CHINESE_MARKER_REGEX.test(cleaned) || CHINESE_LONG_KANJI_REGEX.test(cleaned);
  }

  // ラテン文字等（英語・欧州言語）を含む場合は翻訳。絵文字・記号のみは翻訳不要
  return LATIN_FOREIGN_REGEX.test(cleaned);
}

function replaceRemainingEnglishWithJapanese(text) {
  if (!text) return '';
  return text.replace(/\b([A-Za-z]{2,})\b/g, (match) => {
    const lower = match.toLowerCase();
    if (CHAT_SLANG_MAP[lower]) return CHAT_SLANG_MAP[lower];
    if (EN_WORD_KATAKANA[lower]) return EN_WORD_KATAKANA[lower];
    return match;
  });
}

// 翻訳結果が「記号やスペースが変わっただけ」ではなく、実際に日本語へ変換されたかを厳密に判定
function isValidJapaneseTranslation(originalText, translatedText) {
  if (!translatedText) return false;
  const stripPunct = (s) => s.toLowerCase().replace(/[\s!-/:-@\[-`{-~！？。、…「」『』（）【】・ー]+/g, '');
  if (stripPunct(originalText) === stripPunct(translatedText)) {
    return false; // スペースや疑問符・大文字小文字が変わっただけの場合は未翻訳とみなす
  }
  // 翻訳結果にひらがな・カタカナ・漢字のいずれかが含まれていることを確認
  return /[\u3041-\u3096\u30A1-\u30FA\u30FD-\u30FF\u4E00-\u9FFF]/.test(translatedText);
}

// ブラウザ直接 Google Translate API 呼び出し（429時は即クールダウン設定）
async function fetchGoogleTranslateDirect(text, sourceLang = 'auto') {
  const url = `https://translate.googleapis.com/translate_a/single?client=gtx&sl=${encodeURIComponent(sourceLang)}&tl=ja&dt=t&dt=bd&q=${encodeURIComponent(text)}`;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 3500);
  try {
    const res = await fetch(url, { signal: controller.signal });
    if (res.status === 429) {
      browserGtxCooldownUntil = Date.now() + 60000;
      throw new Error('GTX HTTP 429');
    }
    if (!res.ok) throw new Error(`GTX HTTP ${res.status}`);
    const data = await res.json();
    const chunks = (Array.isArray(data) && Array.isArray(data[0])) ? data[0] : [];
    let translated = chunks.map(c => (Array.isArray(c) && c[0]) ? c[0] : '').join('').trim();
    const detectedLang = (Array.isArray(data) && typeof data[2] === 'string') ? data[2] : sourceLang;

    // もし1単語等で dt=t が原文のまま返した場合、辞書データ (data[1]) に日本語訳があればそちらを採用
    if (
      !isValidJapaneseTranslation(text, translated) &&
      Array.isArray(data[1]) &&
      data[1].length > 0 &&
      Array.isArray(data[1][0]) &&
      Array.isArray(data[1][0][1]) &&
      data[1][0][1].length > 0
    ) {
      translated = data[1][0][1][0];
    }
    return { translated, detectedLang };
  } finally {
    clearTimeout(timer);
  }
}

/**
 * コメントテキストを受け取り、外国語であれば日本語に変換して返す統合関数。
 * この関数の戻り値（日本語テキスト）をビュワー表示とVOICEVOX読み上げの両方に使用する。
 */
async function convertCommentToJapanese(rawText) {
  const trimmed = (typeof rawText === 'string' ? rawText : '').trim();
  if (!trimmed || !settings.translate_enabled) {
    return { text: trimmed, isTranslated: false, lang: 'JA' };
  }

  // 0. メモリキャッシュに翻訳済み結果があれば即座に返す（同一文面の再翻訳・429を完全防止）
  if (translationMemoryCache.has(trimmed)) {
    const cached = translationMemoryCache.get(trimmed);
    if (dotTranslate) dotTranslate.className = 'dot ok';
    if (typeof updateViewerStatus === 'function') updateViewerStatus({ translate: 'ok' });
    setLog(`🌐 翻訳(キャッシュ/${cached.lang}): "${cached.text.slice(0, 22)}"`);
    return cached;
  }

  // 1. 定番の英語スラング・短文に完全一致する場合は即座に日本語へ変換
  const normalizedKey = trimmed.toLowerCase().replace(/[!?.！？。、]+$/g, '').trim();
  if (CHAT_SLANG_MAP[normalizedKey]) {
    const slangJa = CHAT_SLANG_MAP[normalizedKey];
    const resObj = { text: slangJa, isTranslated: true, lang: 'EN' };
    saveTranslationCache(trimmed, resObj);
    setLog(`🌐 翻訳(辞書): "${trimmed}" → "${slangJa}"`);
    if (dotTranslate) dotTranslate.className = 'dot ok';
    if (typeof updateViewerStatus === 'function') updateViewerStatus({ translate: 'ok' });
    return resObj;
  }

  // 2. 日本語判定（ひらがな・カタカナ主体の日本語コメントならそのまま返す）
  if (!needsJapaneseTranslation(trimmed)) {
    return { text: trimmed, isTranslated: false, lang: 'JA' };
  }

  let detectedSourceLang = inferForeignLanguageFromText(trimmed);
  const allowDirectTranslate = (typeof VIEWER_MODE === 'undefined' || VIEWER_MODE.allowBrowserDirectTranslate);
  const allowChromeBridge = (typeof VIEWER_MODE === 'undefined' || VIEWER_MODE.allowChromeTranslateBridge);

  // 3-A. ステージ0-A: ローカル Chrome 内蔵オンデバイス翻訳 (CommentViewer 自体を Chrome で開いている場合)
  if (allowDirectTranslate) {
    const chromeBuiltInRes = await translateWithChromeBuiltIn(trimmed, detectedSourceLang);
    if (chromeBuiltInRes && isValidJapaneseTranslation(trimmed, chromeBuiltInRes.translated)) {
      const finalJa = replaceRemainingEnglishWithJapanese(chromeBuiltInRes.translated);
      const resObj = {
        text: finalJa,
        isTranslated: true,
        lang: (chromeBuiltInRes.detectedLang || detectedSourceLang || 'EN').toUpperCase()
      };
      saveTranslationCache(trimmed, resObj);
      if (dotTranslate) dotTranslate.className = 'dot ok';
      if (typeof updateViewerStatus === 'function') updateViewerStatus({ translate: 'ok' });
      noteTranslationStageSuccess('chrome');
      setLog(`🌐 翻訳完了(Chrome内蔵/${resObj.lang}): "${finalJa.slice(0, 22)}"`);
      return resObj;
    }
  }

  // 3-B. ステージ0-B: OBS ブラウザソース (CEF) から OBS WebSocket 経由で
  //      裏で開いている Chrome 拡張 (jimakuChan-auto-lang) の Chrome 内蔵翻訳を呼び出すブリッジ
  if (allowChromeBridge) {
    const bridgeRes = await translateViaChromeExtensionBridge(trimmed, detectedSourceLang, 1500);
    if (bridgeRes && bridgeRes.ok && isValidJapaneseTranslation(trimmed, bridgeRes.translated)) {
      const finalJa = replaceRemainingEnglishWithJapanese(bridgeRes.translated);
      const resObj = {
        text: finalJa,
        isTranslated: true,
        lang: (bridgeRes.detectedLang || detectedSourceLang || 'EN').toUpperCase()
      };
      saveTranslationCache(trimmed, resObj);
      if (dotTranslate) dotTranslate.className = 'dot ok';
      if (typeof updateViewerStatus === 'function') updateViewerStatus({ translate: 'ok' });
      noteTranslationStageSuccess('bridge');
      setLog(`🌐 翻訳完了(Chrome拡張内蔵/${resObj.lang}): "${finalJa.slice(0, 22)}"`);
      return resObj;
    }
  }

  // 4. ステージ1: ブラウザから直接 Google 翻訳 (Chromeが閉じている時などのフォールバック・429クールダウン制御付き)
  if (allowDirectTranslate && Date.now() >= browserGtxCooldownUntil) {
    try {
      const { translated, detectedLang } = await fetchGoogleTranslateDirect(trimmed, 'auto');
      if (detectedLang && detectedLang !== 'auto') {
        detectedSourceLang = detectedLang.toUpperCase();
      }
      if (isValidJapaneseTranslation(trimmed, translated)) {
        const finalJa = replaceRemainingEnglishWithJapanese(translated);
        const resObj = {
          text: finalJa,
          isTranslated: true,
          lang: (detectedSourceLang || 'EN').toUpperCase()
        };
        saveTranslationCache(trimmed, resObj);
        if (dotTranslate) dotTranslate.className = 'dot ok';
        if (typeof updateViewerStatus === 'function') updateViewerStatus({ translate: 'ok' });
        noteTranslationStageSuccess('google');
        setLog(`🌐 翻訳完了(${resObj.lang}): "${finalJa.slice(0, 22)}"`);
        return resObj;
      }
    } catch (errDirect) {
      // 429 等の場合は無駄なリトライをせずステージ2 (/api/translate) へ進む
    }
  }

  // 5. ステージ2: ローカルサーバー (/api/translate) 経由の翻訳フォールバック
  const serverTranslateController = (typeof AbortController !== 'undefined') ? new AbortController() : null;
  const serverTranslateTimer = serverTranslateController
    ? setTimeout(() => serverTranslateController.abort(), 5000)
    : null;
  try {
    const fetchOpts = {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text: trimmed })
    };
    if (serverTranslateController) {
      fetchOpts.signal = serverTranslateController.signal;
    }
    const res = await fetch(`${API_BASE}/api/translate`, fetchOpts);
    if (res.ok) {
      const data = await res.json();
      if (data.detected_lang && data.detected_lang !== 'error' && data.detected_lang !== 'auto') {
        detectedSourceLang = data.detected_lang.toUpperCase();
      }
      if (isValidJapaneseTranslation(trimmed, data.translated_text)) {
        const finalJa = replaceRemainingEnglishWithJapanese(data.translated_text);
        const resObj = {
          text: finalJa,
          isTranslated: true,
          lang: (data.detected_lang || detectedSourceLang || 'EN').toUpperCase()
        };
        saveTranslationCache(trimmed, resObj);
        if (dotTranslate) dotTranslate.className = 'dot ok';
        if (typeof updateViewerStatus === 'function') updateViewerStatus({ translate: 'ok' });
        noteTranslationStageSuccess('server');
        setLog(`🌐 翻訳完了(Server/${resObj.lang}): "${finalJa.slice(0, 22)}"`);
        return resObj;
      }
    }
  } catch (errServer) {
    console.warn('Server translate fallback:', errServer);
  } finally {
    if (serverTranslateTimer !== null) clearTimeout(serverTranslateTimer);
  }

  // 6. ステージ3: MyMemory 翻訳API フォールバック
  if (allowDirectTranslate) {
    try {
      const langPair = `${detectedSourceLang.toLowerCase()}|ja`;
      const mmUrl = `https://api.mymemory.translated.net/get?q=${encodeURIComponent(trimmed)}&langpair=${encodeURIComponent(langPair)}`;
      const mmRes = await fetch(mmUrl);
      if (mmRes.ok) {
        const mmData = await mmRes.json();
        const mmText = mmData && mmData.responseData && mmData.responseData.translatedText;
        if (isValidJapaneseTranslation(trimmed, mmText)) {
          const finalJa = replaceRemainingEnglishWithJapanese(mmText);
          const resObj = {
            text: finalJa,
            isTranslated: true,
            lang: detectedSourceLang.toUpperCase()
          };
          saveTranslationCache(trimmed, resObj);
          if (dotTranslate) dotTranslate.className = 'dot ok';
          if (typeof updateViewerStatus === 'function') updateViewerStatus({ translate: 'ok' });
          noteTranslationStageSuccess('mymemory');
          setLog(`🌐 翻訳完了(MM/${resObj.lang}): "${finalJa.slice(0, 22)}"`);
          return resObj;
        }
      }
    } catch (errMm) {}
  }

  // 7. 最終フォールバック: 単語辞書でカタカナ・日本語化
  const fallbackJa = replaceRemainingEnglishWithJapanese(trimmed);
  const changed = isValidJapaneseTranslation(trimmed, fallbackJa);
  if (dotTranslate) dotTranslate.className = changed ? 'dot ok' : 'dot warn';
  if (typeof updateViewerStatus === 'function') updateViewerStatus({ translate: changed ? 'ok' : 'warn' });
  // 実ステージは全段失敗した扱い（辞書で拾えても経路の劣化として数える）。
  // ドットの色はこの後に noteTranslationFailure() が劣化状態なら赤へ上書きする。
  noteTranslationFailure();
  return {
    text: fallbackJa,
    isTranslated: changed,
    lang: detectedSourceLang.toUpperCase()
  };
}


/* ========================================================
 * 音声認識字幕ちゃん (v2) 翻訳言語の自動切替 ＆ 5分無発言タイマー制御
 * ＋ Chrome拡張からの翻訳レスポンス (CHROME_TRANSLATE_RES) 受信
 * ======================================================== */
const lblJimakuLang = document.getElementById('lbl-jimaku-lang');
const btnResetJimakuLang = document.getElementById('btn-reset-jimaku-lang');
const JIMAKU_TIMEOUT_MS = 5 * 60 * 1000; // 5分 (300,000ms)
const JIMAKU_LANG_NAMES_JA = {
  'en': '英語', 'ko': '韓国語', 'zh-CN': '中国語', 'zh-TW': '台湾語', 'zh-HK': '香港語',
  'fr': 'フランス語', 'it': 'イタリア語', 'de': 'ドイツ語', 'es': 'スペイン語',
  'pt': 'ポルトガル語', 'ru': 'ロシア語', 'tr': 'トルコ語', 'sv': 'スウェーデン語',
  'pl': 'ポーランド語', 'uk': 'ウクライナ語', 'nl': 'オランダ語', 'id': 'インドネシア語',
  'vi': 'ベトナム語', 'th': 'タイ語', 'ar': 'アラビア語', 'hi': 'ヒンディー語', 'so': 'ソマリ語', 'el': 'ギリシャ語'
};

let jimakuLangState = {
  lang: 'en',
  lastForeignCommentMs: 0
};

// OBS WebSocket 接続（jimakuChan v2 への通知 ＆ Chrome内蔵翻訳ブリッジ送受信）
// - Hub 有効時 (既定 ON): CommentViewer 内で単一の OBSWidgetsHubClient を共有し直接 WS 接続を張らない (Issue #208)
// - ?obs_hub=0 / obs_hub_enabled: false / 非回復フォールバック時のみ旧 createManagedObsClient を起動する
let obsForJimaku = null;
let obsForJimakuConnected = false;
let jimakuObsTransportMode = 'pending'; // 'pending' | 'hub' | 'direct'
let jimakuObsTransportInitEpoch = 0;
let jimakuHubClient = null;
let jimakuHubStarted = false;
let jimakuDirectStarted = false;
let jimakuBeforeUnloadRegistered = false;
let jimakuHubConnected = false;
let jimakuLastSnapshot = null;
const jimakuHubListeners = new Set();

function handleJimakuCustomEvent(raw) {
  const data = (raw && raw.eventData) || raw;
  if (data && data.realm === 'obs-chrome-translate-v1' && data.type === 'CHROME_TRANSLATE_RES' && data.reqId) {
    const pending = pendingChromeBridgeTranslations.get(data.reqId);
    if (pending) {
      clearTimeout(pending.timer);
      pendingChromeBridgeTranslations.delete(data.reqId);
      pending.resolve(data);
    }
  }
}

function isJimakuObsConnected() {
  if (jimakuObsTransportMode === 'hub') {
    return Boolean(jimakuHubClient && jimakuHubConnected);
  }
  return Boolean(obsForJimakuConnected && obsForJimaku);
}

function sendJimakuBroadcastCustomEvent(eventData, { timeoutMs } = {}) {
  if (jimakuObsTransportMode === 'hub') {
    if (!jimakuHubClient || !jimakuHubConnected) {
      return Promise.reject(new Error('OBS Hub is not connected'));
    }
    const opts = Number.isFinite(timeoutMs) ? { timeoutMs } : undefined;
    return jimakuHubClient.sendCommand('BroadcastCustomEvent', { eventData }, opts).then((res) => {
      if (!res || !res.ok) {
        const err = new Error((res && res.error && res.error.message) || 'BroadcastCustomEvent failed');
        err.hubError = res && res.error ? res.error : null;
        throw err;
      }
      return res.data;
    });
  }
  if (!obsForJimakuConnected || !obsForJimaku) {
    return Promise.reject(new Error('OBS is not connected'));
  }
  return obsForJimaku.call('BroadcastCustomEvent', { eventData });
}

function emitSharedHubListener(methodName, ...args) {
  for (const listener of jimakuHubListeners) {
    const fn = listener && listener[methodName];
    if (typeof fn === 'function') {
      try {
        fn(...args);
      } catch (e) {}
    }
  }
}

const jimakuObsClient = window.OBSWidgetsClient.createManagedObsClient({
  reconnectDelayMs: 5000,
  setupListeners: (instance) => {
    instance.on('CustomEvent', handleJimakuCustomEvent);
    if (window.StreamerMode && typeof window.StreamerMode.onObsSetupListeners === 'function') {
      try { window.StreamerMode.onObsSetupListeners(instance); } catch (e) {}
    }
  },
  onConnected: (instance) => {
    obsForJimaku = instance;
    obsForJimakuConnected = true;
    if (window.StreamerMode && typeof window.StreamerMode.onObsConnected === 'function') {
      try { window.StreamerMode.onObsConnected(instance); } catch (e) {}
    }
  },
  onDisconnected: (err) => {
    obsForJimakuConnected = false;
    if (window.StreamerMode && typeof window.StreamerMode.onObsDisconnected === 'function') {
      try { window.StreamerMode.onObsDisconnected(err); } catch (e) {}
    }
  }
});
window.CommentViewerObsClient = jimakuObsClient;

function activateJimakuDirectMode() {
  if (jimakuDirectStarted) return;
  jimakuObsTransportMode = 'direct';
  jimakuDirectStarted = true;
  if (window.CommentViewerSharedHub && window.CommentViewerSharedHub.client === jimakuHubClient) {
    window.CommentViewerSharedHub = null;
  }
  jimakuObsClient.connect();
}

function activateJimakuHubMode() {
  if (jimakuHubStarted) return;
  const hubApi = window.OBSWidgetsHubClient;
  if (!hubApi || typeof hubApi.createObsHubClient !== 'function') {
    activateJimakuDirectMode();
    return;
  }
  jimakuObsTransportMode = 'hub';
  jimakuHubStarted = true;
  const hc = hubApi.createObsHubClient({
    events: ['scene_changed', 'scene_list_changed', 'stream_state_changed', 'custom_event'],
    onSnapshot: (snap) => {
      if (jimakuHubClient !== hc || jimakuObsTransportMode !== 'hub') return;
      jimakuLastSnapshot = snap;
      const ui = typeof hc.getUiState === 'function' ? hc.getUiState() : null;
      jimakuHubConnected = Boolean(ui ? ui.hubConnected : (snap && snap.state === 'connected'));
      emitSharedHubListener('onSnapshot', snap);
    },
    onStateChange: (nextState, meta) => {
      if (jimakuHubClient !== hc || jimakuObsTransportMode !== 'hub') return;
      const ui = typeof hc.getUiState === 'function' ? hc.getUiState() : null;
      jimakuHubConnected = Boolean(nextState === 'connected' && (!ui || ui.transportConnected !== false));
      emitSharedHubListener('onStateChange', nextState, meta);
    },
    onUiStateChange: (ui) => {
      if (jimakuHubClient !== hc || jimakuObsTransportMode !== 'hub') return;
      jimakuHubConnected = Boolean(ui && ui.hubConnected);
      emitSharedHubListener('onUiStateChange', ui);
    },
    onSceneChanged: (data) => {
      if (jimakuHubClient !== hc || jimakuObsTransportMode !== 'hub') return;
      emitSharedHubListener('onSceneChanged', data);
    },
    onSceneListChanged: (data) => {
      if (jimakuHubClient !== hc || jimakuObsTransportMode !== 'hub') return;
      emitSharedHubListener('onSceneListChanged', data);
    },
    onStreamStateChanged: (data) => {
      if (jimakuHubClient !== hc || jimakuObsTransportMode !== 'hub') return;
      emitSharedHubListener('onStreamStateChanged', data);
    },
    onCustomEvent: (eventData, meta) => {
      if (jimakuHubClient !== hc || jimakuObsTransportMode !== 'hub') return;
      handleJimakuCustomEvent(eventData);
      emitSharedHubListener('onCustomEvent', eventData, meta);
    },
    onFallback: (info) => {
      const reason = (info && info.reason) || 'unknown';
      const detail = info && info.message ? `: ${info.message}` : '';
      try {
        console.warn(`[CommentViewer] OBS Hub fallback (${reason})${detail}`);
      } catch (_) {}
      if (info && info.recoverable === false) {
        if (jimakuHubClient === hc) {
          hc.disconnect();
          jimakuHubClient = null;
          jimakuHubConnected = false;
          jimakuLastSnapshot = null;
        }
        emitSharedHubListener('onFallback', info);
        activateJimakuDirectMode();
      } else {
        emitSharedHubListener('onFallback', info);
      }
    }
  });
  jimakuHubClient = hc;
  if (
    !jimakuBeforeUnloadRegistered &&
    typeof window !== 'undefined' &&
    typeof window.addEventListener === 'function'
  ) {
    jimakuBeforeUnloadRegistered = true;
    window.addEventListener('beforeunload', () => {
      jimakuObsTransportInitEpoch += 1;
      if (jimakuHubClient && typeof jimakuHubClient.disconnect === 'function') {
        try { jimakuHubClient.disconnect(); } catch (e) {}
      }
      jimakuHubClient = null;
      jimakuHubConnected = false;
      jimakuLastSnapshot = null;
      jimakuHubListeners.clear();
      if (window.CommentViewerSharedHub) {
        window.CommentViewerSharedHub = null;
      }
    });
  }
  window.CommentViewerSharedHub = {
    client: hc,
    isActive: () => Boolean(jimakuObsTransportMode === 'hub' && jimakuHubClient === hc),
    getLastSnapshot: () => jimakuLastSnapshot,
    subscribe: (handlers) => {
      if (!handlers || typeof handlers !== 'object') return () => {};
      jimakuHubListeners.add(handlers);
      return () => {
        jimakuHubListeners.delete(handlers);
      };
    }
  };
  hc.connect();
}

(function initJimakuObsTransport() {
  const hubApi = window.OBSWidgetsHubClient;
  const hasHubClient = Boolean(
    hubApi &&
    typeof hubApi.createObsHubClient === 'function' &&
    typeof hubApi.resolveObsHubEnabled === 'function'
  );
  const explicitHubOptIn = hasHubClient ? hubApi.resolveObsHubEnabled({ defaultEnabled: null }) : false;
  const env = window.OBSWidgetsEnv || {};

  if (!hasHubClient || explicitHubOptIn === false) {
    activateJimakuDirectMode();
  } else if (explicitHubOptIn === true) {
    activateJimakuHubMode();
  } else if (env.configReady && typeof env.configReady.then === 'function') {
    const initEpoch = ++jimakuObsTransportInitEpoch;
    env.configReady
      .then((sData) => {
        if (initEpoch !== jimakuObsTransportInitEpoch) return;
        if (hubApi.resolveObsHubEnabled({ serverConfig: sData, defaultEnabled: true })) {
          activateJimakuHubMode();
        } else {
          activateJimakuDirectMode();
        }
      })
      .catch(() => {
        if (initEpoch !== jimakuObsTransportInitEpoch) return;
        activateJimakuHubMode();
      });
  } else {
    activateJimakuHubMode();
  }
})();

function normalizeJimakuLang(rawCode) {
  if (!rawCode) return 'en';
  const low = String(rawCode).trim().toLowerCase();
  if (low === 'ja' || low === 'jp' || low === 'auto' || low === 'unknown' || low === 'error' || low === 'foreign') return 'en';
  if (low.startsWith('zh-tw') || low.startsWith('zh-hant')) return 'zh-TW';
  if (low.startsWith('zh-hk')) return 'zh-HK';
  if (low.startsWith('zh')) return 'zh-CN';
  const base = low.split('-')[0];
  return JIMAKU_LANG_NAMES_JA[base] ? base : 'en';
}

function renderJimakuLangStatus() {
  const now = Date.now();
  if (jimakuLangState.lastForeignCommentMs > 0) {
    const elapsed = now - jimakuLangState.lastForeignCommentMs;
    if (elapsed >= JIMAKU_TIMEOUT_MS) {
      // 最後の外国語コメントから5分経過 → 英語(デフォルト)に復帰（OBS WebSocketとサーバーの両方を一貫してリセット）
      notifyForeignCommentToJimakuChan('en', true);
      return;
    }
    if (!lblJimakuLang) return;
    const remSec = Math.max(0, Math.ceil((JIMAKU_TIMEOUT_MS - elapsed) / 1000));
    const m = Math.floor(remSec / 60);
    const s = remSec % 60;
    const jaName = JIMAKU_LANG_NAMES_JA[jimakuLangState.lang] || jimakuLangState.lang.toUpperCase();
    lblJimakuLang.textContent = `🎬 字幕ちゃん翻訳: ${jaName} (${jimakuLangState.lang.toUpperCase()}) ⏱ ${m}:${String(s).padStart(2, '0')}`;
    lblJimakuLang.style.color = '#fde047';
  } else {
    if (!lblJimakuLang) return;
    lblJimakuLang.textContent = '🎬 字幕ちゃん翻訳: 英語 (EN / デフォルト)';
    lblJimakuLang.style.color = '#7dd3fc';
  }
}

if (typeof VIEWER_MODE === 'undefined' || VIEWER_MODE.allowJimakuSync) {
  setInterval(renderJimakuLangStatus, 1000);
}

async function notifyForeignCommentToJimakuChan(detectedLangCode, isReset = false) {
  if (typeof VIEWER_MODE !== 'undefined' && !VIEWER_MODE.allowJimakuSync) return;
  if (isReset) {
    jimakuLangState.lang = 'en';
    jimakuLangState.lastForeignCommentMs = 0;
  } else {
    const norm = normalizeJimakuLang(detectedLangCode);
    jimakuLangState.lang = norm;
    // 外国語コメントが来るたびに現在時刻で5分タイマーをリセット（同じ外国語が続く場合も5分延長）
    jimakuLangState.lastForeignCommentMs = Date.now();
  }
  renderJimakuLangStatus();

  // 1. OBS WebSocket / Hub 経由で jimakuChan v2 側へ即時通知
  if (isJimakuObsConnected()) {
    sendJimakuBroadcastCustomEvent({
      realm: 'obs-subtitle-lang-v1',
      type: 'FOREIGN_COMMENT_LANG',
      lang: jimakuLangState.lang,
      reset: Boolean(isReset),
      timestamp: Date.now()
    }).catch(() => {});
  }

  // 2. server.py (/api/subtitle/lang) にも同期保存
  authFetch(`${API_BASE}/api/subtitle/lang`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      lang: jimakuLangState.lang,
      reset: Boolean(isReset)
    })
  }).catch(() => {});
}

if (btnResetJimakuLang) {
  btnResetJimakuLang.addEventListener('click', () => {
    notifyForeignCommentToJimakuChan('en', true);
    setLog('🎬 字幕ちゃんの翻訳言語を英語(デフォルト)にリセットしました');
  });
}

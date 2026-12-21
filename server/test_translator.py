import io
import json
import os
import shutil
import subprocess
import unittest
from unittest.mock import patch

import server.translator as translator_mod
from server.translator import (
    infer_foreign_lang,
    is_probably_japanese,
    translate_to_japanese,
)

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TRANSLATOR_JS_PATH = os.path.join(REPO_ROOT, "CommentViewer", "js", "translator-jimaku.js")


class TestPythonTranslatorDetection(unittest.TestCase):
    def test_halfwidth_kana_only_is_japanese(self):
        self.assertTrue(is_probably_japanese("ｺﾝﾊﾞﾝﾜ"))
        self.assertTrue(is_probably_japanese("ｦｧｨｩｪｫｬｭｮｯｰｱｲｳｴｵｶｷｸｹｺｻｼｽｾｿﾀﾁﾂﾃﾄﾅﾆﾇﾈﾉﾊﾋﾌﾍﾎﾏﾐﾑﾒﾓﾔﾕﾖﾗﾘﾙﾚﾛﾜﾝ"))
        self.assertTrue(is_probably_japanese("ｶﾞﾝﾊﾞﾚ!"))

    def test_halfwidth_kana_mixed_with_fullwidth_is_japanese(self):
        self.assertTrue(is_probably_japanese("ｺﾝﾊﾞﾝﾜです"))
        self.assertTrue(is_probably_japanese("今日ｺﾝﾊﾞﾝﾜ"))
        self.assertTrue(is_probably_japanese("ナイスｺﾒﾝﾄ"))

    def test_issue_100_reproduction_cases_stay_japanese_without_network(self):
        repro_cases = [
            "FP泣かせ",
            "IT長者",
            "Twitch配信者",
            "Twitch配信者が増えてる",
            "こういうの大好き",
        ]
        with patch("server.translator.urllib.request.urlopen") as mock_urlopen:
            for text in repro_cases:
                with self.subTest(text=text):
                    self.assertTrue(is_probably_japanese(text))
                    result = translate_to_japanese(text)
                    self.assertEqual(
                        result,
                        {
                            "original_text": text,
                            "translated_text": text,
                            "detected_lang": "ja",
                            "is_translated": False,
                        },
                    )
            mock_urlopen.assert_not_called()

    def test_short_kanji_and_brand_mixes_are_japanese(self):
        japanese_cases = [
            "感謝",
            "草",
            "神回",
            "東京特許許可局局長",  # 9文字漢字境界 (< 10)
            "OBS設定完了",
            "Nintendo Switch買った",
            "TypeScript入門",
            "你好ってどういう意味？",
        ]
        for text in japanese_cases:
            with self.subTest(text=text):
                self.assertTrue(is_probably_japanese(text))
                self.assertNotEqual(infer_foreign_lang(text), "zh-CN")

    def test_foreign_regression_cases_are_detected(self):
        english_cases = ["Hello world", "good morning", "This stream is awesome!"]
        for text in english_cases:
            with self.subTest(lang="en", text=text):
                self.assertFalse(is_probably_japanese(text))
                self.assertEqual(infer_foreign_lang(text), "en")

        korean_cases = ["안녕하세요", "오늘 방송 너무 재미있어요!", "Twitch 방송 좋아요"]
        for text in korean_cases:
            with self.subTest(lang="ko", text=text):
                self.assertFalse(is_probably_japanese(text))
                self.assertEqual(infer_foreign_lang(text), "ko")

        chinese_marker_cases = [
            "你好",
            "谢谢主播",
            "你们好吗",
            "这个直播太棒了",
            "Twitch主播你很厉害",
            "你們好嗎",
            "這個很好",
            "真的嗎",
        ]
        for text in chinese_marker_cases:
            with self.subTest(lang="zh-marker", text=text):
                self.assertFalse(is_probably_japanese(text))
                self.assertEqual(infer_foreign_lang(text), "zh-CN")

        chinese_long_kanji_cases = [
            "漢字十文字連続中国語",  # 10文字境界 (== 10)
            "今日天気非常良好大家一起加油",
            "今日天気非常良好，大家一起加油！",
            "今日天気非常…良好大家一起加油",  # U+2026 を挟んだ 10文字以上
        ]
        for text in chinese_long_kanji_cases:
            with self.subTest(lang="zh-long", text=text):
                self.assertFalse(is_probably_japanese(text))
                self.assertEqual(infer_foreign_lang(text), "zh-CN")

    def test_translate_to_japanese_translates_foreign_regressions(self):
        cases = [
            ("This stream is awesome!", "en", "この配信は最高です！"),
            ("안녕하세요", "ko", "こんにちは"),
            ("你好", "zh-CN", "こんにちは"),
            ("今日天気非常良好大家一起加油", "zh-CN", "今日は天気がとても良いのでみんなで頑張ろう"),
        ]

        class _FakeResp:
            def __init__(self, payload):
                self._buf = io.BytesIO(json.dumps(payload).encode("utf-8"))

            def read(self):
                return self._buf.getvalue()

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

        translator_mod._TRANSLATION_CACHE.clear()
        translator_mod._GTX_COOLDOWN_UNTIL = 0.0
        for raw, lang, ja_text in cases:
            with self.subTest(raw=raw, lang=lang):
                payload = [[[ja_text, raw, None, None, 10]], None, lang]
                with patch("server.translator.urllib.request.urlopen", return_value=_FakeResp(payload)) as mock_urlopen:
                    res = translate_to_japanese(raw)
                mock_urlopen.assert_called_once()
                self.assertTrue(res["is_translated"])
                self.assertEqual(res["detected_lang"], lang)
                self.assertEqual(res["translated_text"], ja_text)
        translator_mod._TRANSLATION_CACHE.clear()

    def test_other_foreign_languages_inference(self):
        cases = [
            ("Bonjour, comment ça va?", "fr"),
            ("¡Hola! Gracias", "es"),
            ("Danke schön", "de"),
            ("Muito obrigado!", "pt"),
            ("Привет!", "ru"),
            ("สวัสดีครับ", "th"),
            ("नमस्ते", "hi"),
        ]
        for text, expected_lang in cases:
            with self.subTest(text=text, expected_lang=expected_lang):
                self.assertFalse(is_probably_japanese(text))
                self.assertEqual(infer_foreign_lang(text), expected_lang)

    def test_t3_input_boundaries(self):
        non_translatable = ["", "   ", None, 123, "www", "8888", "８８８８", "😂😂😂", "https://example.com"]
        with patch("server.translator.urllib.request.urlopen") as mock_urlopen:
            for val in non_translatable:
                with self.subTest(val=val):
                    self.assertTrue(is_probably_japanese(val))
                    res = translate_to_japanese(val)
                    self.assertFalse(res["is_translated"])
                    self.assertEqual(res["detected_lang"], "ja")
            mock_urlopen.assert_not_called()

        # URL 内のかなは本文の英語判定を打ち消さない
        self.assertFalse(is_probably_japanese("Hello https://example.com/あ"))
        self.assertEqual(infer_foreign_lang("Hello https://example.com/あ"), "en")

    def test_translate_to_japanese_skips_halfwidth_kana(self):
        result = translate_to_japanese("ｺﾝﾊﾞﾝﾜ")
        self.assertEqual(
            result,
            {
                "original_text": "ｺﾝﾊﾞﾝﾜ",
                "translated_text": "ｺﾝﾊﾞﾝﾜ",
                "detected_lang": "ja",
                "is_translated": False,
            },
        )


class TestJsTranslatorDetectionAndPipeline(unittest.TestCase):
    def _run_js(self, test_body):
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node is not installed in PATH")

        script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const jsPath = process.argv[1];
const testFnSource = process.argv[2];
const code = fs.readFileSync(jsPath, 'utf8');

function createHarness(options = {}) {
  const calls = {
    chromeDetect: 0,
    chromeTranslate: 0,
    obsBridge: 0,
    fetch: [],
  };
  const fetchImpl = options.fetchImpl || (async () => {
    return { ok: false, status: 500, json: async () => ({}) };
  });
  const obsCallImpl = options.obsCallImpl || (async () => {
    calls.obsBridge += 1;
    return {};
  });

  const sandbox = {
    console: { warn() {}, log() {}, error() {} },
    Date,
    Math,
    Map,
    Set,
    Promise,
    AbortController,
    URLSearchParams,
    encodeURIComponent,
    setTimeout: (fn, ms) => {
      const t = setTimeout(fn, Math.min(Number(ms) || 0, 20));
      if (t && typeof t.unref === 'function') t.unref();
      return t;
    },
    clearTimeout: (id) => clearTimeout(id),
    setInterval: () => 1,
    clearInterval: () => {},
    API_BASE: 'http://127.0.0.1:8080',
    settings: { translate_enabled: true },
    dotTranslate: { className: '', title: '' },
    lblJimakuLang: null,
    btnResetJimakuLang: null,
    updateViewerStatus: () => {},
    setLog: () => {},
    authFetch: async () => ({ ok: true, json: async () => ({}) }),
    fetch: async (url, init) => {
      calls.fetch.push(url);
      return fetchImpl(url, init);
    },
    document: {
      getElementById: () => null,
    },
    window: {
      Translator: options.Translator || undefined,
      LanguageDetector: options.LanguageDetector || undefined,
      OBSWidgetsHubClient: {
        createObsHubClient: () => ({
          connect() {},
          disconnect() {},
          sendCommand: async (method, params) => ({ ok: true, data: await obsCallImpl(method, params) }),
        }),
      },
      OBSWidgetsClient: {
        createManagedObsClient: () => ({
          connect() {},
          disconnect() {},
          call: obsCallImpl,
        }),
      },
    },
  };
  sandbox.window.window = sandbox.window;

  vm.createContext(sandbox);
  vm.runInContext(code, sandbox, { filename: 'CommentViewer/js/translator-jimaku.js' });
  if (options.obsConnected) {
    vm.runInContext('jimakuHubConnected = true;', sandbox);
  }
  return { sandbox, calls };
}

(async () => {
  const runner = vm.runInThisContext('(' + testFnSource + ')');
  await runner({ createHarness, assert });
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
        proc = subprocess.run(
            [node_bin, "-e", script, TRANSLATOR_JS_PATH, test_body],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"JS translator test failed:\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}",
        )

    def test_js_detection_issue_100_and_regressions(self):
        js_test = r"""
async ({ createHarness, assert }) => {
  const { sandbox } = createHarness();
  const needs = sandbox.needsJapaneseTranslation;
  const infer = sandbox.inferForeignLanguageFromText;

  // Issue #100 再現ケース1〜4 + 正常ケース
  for (const text of [
    'FP泣かせ',
    'IT長者',
    'Twitch配信者',
    'Twitch配信者が増えてる',
    'こういうの大好き',
  ]) {
    assert.strictEqual(needs(text), false, `expected no translation for: ${text}`);
  }

  // 日本語の短文漢字・半角カナ・ブランド名混在・9文字漢字境界
  for (const text of [
    '感謝',
    '草',
    '神回',
    'ｺﾝﾊﾞﾝﾜ',
    '今日ｺﾝﾊﾞﾝﾜ',
    '東京特許許可局局長',
    'OBS設定完了',
    'Nintendo Switch買った',
    'TypeScript入門',
    '你好ってどういう意味？',
  ]) {
    assert.strictEqual(needs(text), false, `expected Japanese for: ${text}`);
    assert.notStrictEqual(infer(text), 'ZH-CN', `must not infer ZH-CN for: ${text}`);
  }

  // 外国語回帰ケース: 英語
  for (const text of ['Hello world', 'good morning', 'This stream is awesome!']) {
    assert.strictEqual(needs(text), true, `expected EN translation for: ${text}`);
    assert.strictEqual(infer(text), 'EN', `expected EN lang for: ${text}`);
  }

  // 外国語回帰ケース: 韓国語
  for (const text of ['안녕하세요', '오늘 방송 너무 재미있어요!', 'Twitch 방송 좋아요']) {
    assert.strictEqual(needs(text), true, `expected KO translation for: ${text}`);
    assert.strictEqual(infer(text), 'KO', `expected KO lang for: ${text}`);
  }

  // 外国語回帰ケース: 中国語固有字マーカー（簡体字・繁体字）
  for (const text of [
    '你好',
    '谢谢主播',
    '你们好吗',
    '这个直播太棒了',
    'Twitch主播你很厉害',
    '你們好嗎',
    '這個很好',
    '真的嗎',
  ]) {
    assert.strictEqual(needs(text), true, `expected ZH-CN marker translation for: ${text}`);
    assert.strictEqual(infer(text), 'ZH-CN', `expected ZH-CN lang for: ${text}`);
  }

  // 外国語回帰ケース: 10文字以上の漢字のみの中国語文
  for (const text of [
    '漢字十文字連続中国語',
    '今日天気非常良好大家一起加油',
    '今日天気非常良好，大家一起加油！',
    '今日天気非常…良好大家一起加油',
  ]) {
    assert.strictEqual(needs(text), true, `expected ZH-CN long-kanji translation for: ${text}`);
    assert.strictEqual(infer(text), 'ZH-CN', `expected ZH-CN lang for: ${text}`);
  }

  // その他外国語の言語推定
  assert.strictEqual(needs('Bonjour, comment ça va?'), true);
  assert.strictEqual(infer('Bonjour, comment ça va?'), 'FR');
  assert.strictEqual(needs('¡Hola! Gracias'), true);
  assert.strictEqual(infer('¡Hola! Gracias'), 'ES');
  assert.strictEqual(needs('Danke schön'), true);
  assert.strictEqual(infer('Danke schön'), 'DE');
  assert.strictEqual(needs('Muito obrigado!'), true);
  assert.strictEqual(infer('Muito obrigado!'), 'PT');
  assert.strictEqual(needs('Привет!'), true);
  assert.strictEqual(infer('Привет!'), 'RU');
  assert.strictEqual(needs('مرحبا'), true);
  assert.strictEqual(infer('مرحبا'), 'AR');
  assert.strictEqual(needs('สวัสดีครับ'), true);
  assert.strictEqual(infer('สวัสดีครับ'), 'TH');
  assert.strictEqual(needs('नमस्ते'), true);
  assert.strictEqual(infer('नमस्ते'), 'HI');

  // T3 入力境界
  for (const val of ['', '   ', null, undefined, 123, 'www', '8888', '８８８８', '😂😂😂', 'https://example.com']) {
    assert.strictEqual(needs(val), false, `expected boundary false for: ${String(val)}`);
  }
  assert.strictEqual(infer(null), 'EN');
  assert.strictEqual(infer(123), 'EN');
  assert.strictEqual(needs('Hello https://example.com/あ'), true);
  assert.strictEqual(infer('Hello https://example.com/あ'), 'EN');
}
"""
        self._run_js(js_test)

    def test_js_convert_comment_to_japanese_end_to_end_and_pipeline_order(self):
        js_test = r"""
async ({ createHarness, assert }) => {
  // 1. Issue #100 再現ケースはパイプラインの各ステージを一切呼ばず原文を返す
  {
    let externalCalled = 0;
    const { sandbox } = createHarness({
      obsConnected: true,
      Translator: {
        availability: async () => 'available',
        create: async () => ({
          translate: async () => {
            externalCalled += 1;
            return '誤訳';
          },
        }),
      },
      LanguageDetector: {
        create: async () => ({
          detect: async () => {
            externalCalled += 1;
            return [{ detectedLanguage: 'en' }];
          },
        }),
      },
      obsCallImpl: async () => {
        externalCalled += 1;
        return {};
      },
      fetchImpl: async () => {
        externalCalled += 1;
        return { ok: true, status: 200, json: async () => ({}) };
      },
    });

    for (const text of [
      'FP泣かせ',
      'IT長者',
      'Twitch配信者',
      'Twitch配信者が増えてる',
      'こういうの大好き',
    ]) {
      const res = await sandbox.convertCommentToJapanese(text);
      assert.deepStrictEqual(
        JSON.parse(JSON.stringify(res)),
        { text, isTranslated: false, lang: 'JA' },
        `unexpected translation for: ${text}`
      );
    }
    const nonStrRes = await sandbox.convertCommentToJapanese(123);
    assert.deepStrictEqual(
      JSON.parse(JSON.stringify(nonStrRes)),
      { text: '', isTranslated: false, lang: 'JA' }
    );
    assert.strictEqual(externalCalled, 0, 'Japanese comments must not trigger any translation API');
  }

  // 2. CHAT_SLANG_MAP の挙動が壊れていないこと
  {
    const { sandbox, calls } = createHarness();
    const res1 = await sandbox.convertCommentToJapanese('gg');
    assert.deepStrictEqual(JSON.parse(JSON.stringify(res1)), {
      text: 'グッドゲーム！',
      isTranslated: true,
      lang: 'EN',
    });
    const res2 = await sandbox.convertCommentToJapanese('hello!');
    assert.deepStrictEqual(JSON.parse(JSON.stringify(res2)), {
      text: 'こんにちは！',
      isTranslated: true,
      lang: 'EN',
    });
    assert.strictEqual(calls.fetch.length, 0);
  }

  // 3. 外国語回帰ケース (英語 / 韓国語 / 中国語固有字 / 10文字以上漢字のみ中国語) が翻訳されること
  {
    const mockMap = new Map([
      ['This stream is awesome!', [[['この配信は最高です！']], null, 'en']],
      ['안녕하세요', [[['こんにちは']], null, 'ko']],
      ['你好', [[['こんにちは']], null, 'zh-CN']],
      ['今日天気非常良好大家一起加油', [[['今日は天気がとても良いのでみんなで頑張ろう']], null, 'zh-CN']],
    ]);
    const { sandbox } = createHarness({
      fetchImpl: async (url) => {
        if (url.startsWith('https://translate.googleapis.com/')) {
          const parsed = new URL(url);
          const q = parsed.searchParams.get('q');
          const payload = mockMap.get(q);
          return { ok: true, status: 200, json: async () => payload };
        }
        return { ok: false, status: 404, json: async () => ({}) };
      },
    });

    const enRes = await sandbox.convertCommentToJapanese('This stream is awesome!');
    assert.strictEqual(enRes.isTranslated, true);
    assert.strictEqual(enRes.lang, 'EN');
    assert.strictEqual(enRes.text, 'この配信は最高です！');

    const koRes = await sandbox.convertCommentToJapanese('안녕하세요');
    assert.strictEqual(koRes.isTranslated, true);
    assert.strictEqual(koRes.lang, 'KO');
    assert.strictEqual(koRes.text, 'こんにちは');

    const zhMarkerRes = await sandbox.convertCommentToJapanese('你好');
    assert.strictEqual(zhMarkerRes.isTranslated, true);
    assert.strictEqual(zhMarkerRes.lang, 'ZH-CN');
    assert.strictEqual(zhMarkerRes.text, 'こんにちは');

    const zhLongRes = await sandbox.convertCommentToJapanese('今日天気非常良好大家一起加油');
    assert.strictEqual(zhLongRes.isTranslated, true);
    assert.strictEqual(zhLongRes.lang, 'ZH-CN');
    assert.strictEqual(zhLongRes.text, '今日は天気がとても良いのでみんなで頑張ろう');
  }

  // 4. パイプライン段階構成 (Chrome内蔵 -> 拡張ブリッジ -> GTX -> Server -> MyMemory) の順序維持確認
  {
    const order = [];
    const { sandbox } = createHarness({
      obsConnected: true,
      Translator: {
        availability: async () => 'available',
        create: async () => ({
          translate: async () => {
            order.push('chrome');
            return ''; // invalid -> fall through
          },
        }),
      },
      obsCallImpl: async () => {
        order.push('bridge');
        return {};
      },
      fetchImpl: async (url) => {
        if (url.startsWith('https://translate.googleapis.com/')) {
          order.push('gtx');
          return { ok: false, status: 500, json: async () => ({}) };
        }
        if (url.endsWith('/api/translate')) {
          order.push('server');
          return { ok: false, status: 500, json: async () => ({}) };
        }
        if (url.startsWith('https://api.mymemory.translated.net/')) {
          order.push('mymemory');
          return {
            ok: true,
            status: 200,
            json: async () => ({ responseData: { translatedText: 'テスト翻訳' } }),
          };
        }
        return { ok: false, status: 404, json: async () => ({}) };
      },
    });

    const res = await sandbox.convertCommentToJapanese('Some unknown english sentence');
    assert.strictEqual(res.isTranslated, true);
    assert.strictEqual(res.text, 'テスト翻訳');
    assert.deepStrictEqual(order, ['chrome', 'bridge', 'gtx', 'server', 'mymemory']);
  }
}
"""
        self._run_js(js_test)


if __name__ == "__main__":
    unittest.main()

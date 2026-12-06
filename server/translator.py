"""
外国語コメント翻訳モジュール (server/translator.py)
- 日本語判定・翻訳結果の妥当性検証・インメモリ翻訳キャッシュ
- Google Translate (GTX) ＆ MyMemory API による日本語翻訳（429クールダウン制御付き）
"""

import re
import time
import json
import threading
import urllib.request
import urllib.error
import urllib.parse
from collections import OrderedDict

from .config import SSL_CONTEXT

JP_KANA_REGEX = re.compile(r"[\u3041-\u3096\u309D-\u309F\u30A1-\u30FA\u30FD-\u30FF\uFF66-\uFF9D]")  # ひらがな・カタカナ（半角カタカナ含む）
JP_CHAR_REGEX = JP_KANA_REGEX
KANJI_REGEX = re.compile(r"[\u4E00-\u9FFF]")
CHINESE_MARKER_REGEX = re.compile(
    r"[你您们这吗么谁谢请欢爱听说话语读时间个为对错还进过问题觉见开关门长电脑网书乐戏给让样东经现认识发实该无动两妳們這嗎麼沒說對聽歡樣覺喔啦吧啊呢很]"
)
CHINESE_LONG_KANJI_REGEX = re.compile(r"[\u4E00-\u9FFF]{10,}")
NON_CJK_FOREIGN_SCRIPT_REGEX = re.compile(r"[\uAC00-\uD7AF\u1100-\u11FF\u0400-\u04FF\u0600-\u06FF\u0E00-\u0E7F\u0900-\u097F]")
LATIN_FOREIGN_REGEX = re.compile(r"[A-Za-z\u00C0-\u024F\u0370-\u03FF]")
_URL_REGEX = re.compile(r"https?://\S+", re.IGNORECASE)
_NOISE_REGEX = re.compile(
    r"[0-9０-９\s!-/:-@\[-`{-~\u2026\u3000-\u3004\u3006-\u303F\uFF01-\uFF0F\uFF1A-\uFF20\uFF3B-\uFF40\uFF5B-\uFF65・ーｗＷwW８8]+"
)
HAS_LETTER_REGEX = re.compile(r"[A-Za-z\u00C0-\u024F\u0400-\u04FF\uAC00-\uD7AF\u4E00-\u9FFF]")

# 翻訳キャッシュ（最大300件）と GTX 429 レート制限クールダウン管理
_TRANSLATION_CACHE = OrderedDict()
_TRANSLATION_CACHE_MAX = 300
_CACHE_LOCK = threading.Lock()
_GTX_COOLDOWN_UNTIL = 0.0


def _strip_urls(text):
    return _URL_REGEX.sub("", text)


def _clean_text_for_detection(text_without_urls):
    return _NOISE_REGEX.sub("", text_without_urls)


def _is_likely_chinese(text):
    if not isinstance(text, str) or not text:
        return False
    no_url = _strip_urls(text)
    if JP_KANA_REGEX.search(no_url):
        return False
    cleaned = _clean_text_for_detection(no_url)
    if not cleaned or not KANJI_REGEX.search(cleaned):
        return False
    return bool(CHINESE_MARKER_REGEX.search(cleaned) or CHINESE_LONG_KANJI_REGEX.search(cleaned))


def infer_foreign_lang(text):
    """GTXが429等で言語コードを返せなかった場合の文字種・特徴語ベースの言語推定"""
    if not isinstance(text, str) or not text:
        return "en"
    no_url = _strip_urls(text)
    if re.search(r"[\uAC00-\uD7AF\u1100-\u11FF]", no_url):
        return "ko"
    if re.search(r"[\u0400-\u04FF]", no_url):
        return "ru"
    if re.search(r"[\u0600-\u06FF]", no_url):
        return "ar"
    if re.search(r"[\u0E00-\u0E7F]", no_url):
        return "th"
    if re.search(r"[\u0900-\u097F]", no_url):
        return "hi"
    if _is_likely_chinese(no_url):
        return "zh-CN"
    low = f" {no_url.lower()} "
    if re.search(r"[àâçéèêëîïôùûüœ]", low) or any(w in low for w in (" tu ", " vous ", " suis ", " est ", " combien ", " merci ", " bonjour ")):
        return "fr"
    if re.search(r"[ñ¿¡]", low) or any(w in low for w in (" hola ", " gracias ", " cómo ", " estas ", " muy ")):
        return "es"
    if re.search(r"[äöüß]", low) or any(w in low for w in (" ich ", " nicht ", " danke ", " gut ")):
        return "de"
    if re.search(r"[ãõ]", low) or any(w in low for w in (" obrigado ", " muito ", " bom ")):
        return "pt"
    return "en"


def is_probably_japanese(text):
    """ひらがな・カタカナ主体および中国語判定に当たらない漢字文を日本語と判定。英数字・記号・絵文字のみも翻訳不要"""
    if not isinstance(text, str) or not text:
        return True
    no_url = _strip_urls(text)
    cleaned = _clean_text_for_detection(no_url)
    if not cleaned:
        return True
    if JP_KANA_REGEX.search(no_url):
        return True
    if NON_CJK_FOREIGN_SCRIPT_REGEX.search(cleaned):
        return False
    if KANJI_REGEX.search(cleaned):
        return not bool(CHINESE_MARKER_REGEX.search(cleaned) or CHINESE_LONG_KANJI_REGEX.search(cleaned))
    return not bool(LATIN_FOREIGN_REGEX.search(cleaned))


def is_valid_japanese_translation(original_text, translated_text):
    """スペースや疑問符が変わっただけの未翻訳を除外し、日本語文字が含まれているか判定"""
    if not translated_text:
        return False
    strip_re = re.compile(r"[\s!-/:-@\[-`{-~！？。、…「」『』（）【】・ー]+")
    if strip_re.sub("", original_text.lower()) == strip_re.sub("", translated_text.lower()):
        return False
    return bool(re.search(r"[\u3041-\u3096\u30A1-\u30FA\u30FD-\u30FF\u4E00-\u9FFF]", translated_text))


def _save_cache(raw_text, result_dict):
    with _CACHE_LOCK:
        _TRANSLATION_CACHE[raw_text] = result_dict
        _TRANSLATION_CACHE.move_to_end(raw_text)
        while len(_TRANSLATION_CACHE) > _TRANSLATION_CACHE_MAX:
            _TRANSLATION_CACHE.popitem(last=False)


def translate_to_japanese(text):
    """外国語テキストを日本語へ翻訳する。すでに日本語の場合や記号のみはそのまま返す"""
    global _GTX_COOLDOWN_UNTIL
    raw = text.strip() if isinstance(text, str) else ""
    if not raw or is_probably_japanese(raw):
        return {
            "original_text": raw,
            "translated_text": raw,
            "detected_lang": "ja",
            "is_translated": False
        }

    # 0. キャッシュヒット時は外部APIを叩かず即返却（429防止）
    with _CACHE_LOCK:
        if raw in _TRANSLATION_CACHE:
            _TRANSLATION_CACHE.move_to_end(raw)
            return _TRANSLATION_CACHE[raw]

    detected_source = infer_foreign_lang(raw)
    now = time.time()

    # 1. Google Translate GTX エンドポイント（1回のみ試行、429発生時は60秒間クールダウンしてスキップ）
    if now >= _GTX_COOLDOWN_UNTIL:
        url = (
            "https://translate.googleapis.com/translate_a/single?"
            f"client=gtx&sl=auto&tl=ja&dt=t&dt=bd&q={urllib.parse.quote(raw)}"
        )
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
                )
            },
            method="GET"
        )
        try:
            with urllib.request.urlopen(req, context=SSL_CONTEXT, timeout=3.5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                chunks = data[0] if isinstance(data, list) and len(data) > 0 and isinstance(data[0], list) else []
                translated = "".join([c[0] for c in chunks if isinstance(c, list) and len(c) > 0 and c[0]]).strip()
                detected_lang = data[2] if isinstance(data, list) and len(data) > 2 and isinstance(data[2], str) else ""
                if detected_lang and detected_lang != "auto":
                    detected_source = detected_lang

                if not is_valid_japanese_translation(raw, translated) and isinstance(data, list) and len(data) > 1 and isinstance(data[1], list):
                    try:
                        translated = data[1][0][1][0]
                    except Exception:
                        pass

                if is_valid_japanese_translation(raw, translated):
                    res = {
                        "original_text": raw,
                        "translated_text": translated,
                        "detected_lang": detected_source,
                        "is_translated": True
                    }
                    _save_cache(raw, res)
                    return res
        except urllib.error.HTTPError as e:
            if e.code == 429:
                # 429 Too Many Requests の場合は60秒間GTXをクールダウンし、MyMemoryへ静かにフォールバック
                _GTX_COOLDOWN_UNTIL = time.time() + 60.0
            else:
                print(f"Translate GTX HTTP error ({e.code}): {e}")
        except Exception as e:
            print(f"Translate GTX error: {e}")

    # 2. MyMemory 翻訳API フォールバック（GTXが429クールダウン中も即座にこちらで処理）
    try:
        lang_pair = f"{detected_source if detected_source != 'auto' else 'en'}|ja"
        mm_url = f"https://api.mymemory.translated.net/get?q={urllib.parse.quote(raw)}&langpair={urllib.parse.quote(lang_pair)}"
        req_mm = urllib.request.Request(
            mm_url,
            headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"},
            method="GET"
        )
        with urllib.request.urlopen(req_mm, context=SSL_CONTEXT, timeout=4) as resp_mm:
            mm_data = json.loads(resp_mm.read().decode("utf-8"))
            mm_text = (mm_data.get("responseData") or {}).get("translatedText", "").strip()
            if is_valid_japanese_translation(raw, mm_text):
                res = {
                    "original_text": raw,
                    "translated_text": mm_text,
                    "detected_lang": detected_source,
                    "is_translated": True
                }
                _save_cache(raw, res)
                return res
    except Exception as e:
        print(f"Translate MyMemory error: {e}")

    return {
        "original_text": raw,
        "translated_text": raw,
        "detected_lang": detected_source,
        "is_translated": False
    }

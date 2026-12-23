"""配信準備補助ボード (Issue #191 Phase 1 / Phase 2) バックエンドモジュール。

- data/stream_prep.json への原子保存（RLock + 0o600 + fsync + os.replace）と破損退避（ST-2/ST-4）
- 3 プラットフォーム（Twitch / YouTube Live / ツイキャスライブ）の連携状態集約（外部 API 未呼出）
- 「タイトル＋カテゴリ」ストック・プラットフォーム別テンプレート・カテゴリ履歴の検証と永続化
- 4 種プレースホルダー（{title}, {category}, {end_time}, {date}）の 1 パス単純置換と制約検証
- 一括適用オーケストレーション（Twitch 既存 API / YouTube 既存枠作成 / ツイキャス コピー支援、部分失敗許容）
- Phase 2: 固定コメント別系統ストック（最大 20 件）・設定永続化・Twitch 2 段階投稿＆無期限ピン留め・
  OBS Hub 配信開始連動自動送信（オプトイン・遅延調整・重複防止）・非秘密構造化診断ログ
"""
from __future__ import annotations

from collections import deque
import copy
from datetime import datetime, timezone
import json
import os
import re
import sys
import tempfile
import threading
import time
from typing import Any, Callable

from .config import DATA_DIR, OPTIONAL_PINNED_COMMENT_SCOPES, load_twitch_config, save_twitch_config
from .twitch_api import (
    get_broadcaster_id_by_login,
    get_twitch_pinned_message,
    pin_twitch_chat_message,
    send_twitch_chat_message,
    twitch_request,
    validate_twitch_token,
)
from .youtube_live_api import (
    ALLOWED_PRIVACY_STATUSES,
    ALLOWED_YOUTUBE_CATEGORY_IDS,
    ERROR_CATEGORY_LABELS as YT_ERROR_CATEGORY_LABELS,
    YOUTUBE_CATEGORY_TITLES,
    YOUTUBE_VIDEO_CATEGORIES,
    YouTubeLiveApiError,
    create_and_bind_broadcast as yt_create_and_bind_broadcast,
    get_youtube_live_status,
)

SCHEMA_VERSION = 1
STREAM_PREP_FILE = os.path.join(DATA_DIR, "stream_prep.json")

PLATFORMS = ("twitch", "youtube", "twitcasting")
PLACEHOLDERS = ("title", "category", "end_time", "date")
_PLACEHOLDER_RE = re.compile(r"\{(title|category|end_time|date)\}")
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
_PRESET_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_DIGITS_RE = re.compile(r"^[0-9]+$")
_TIME_HHMM_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")

MAX_PRESETS = 20
MAX_PINNED_PRESETS = 20
MAX_RECENT_CATEGORIES = 20
MAX_LABEL_LEN = 80
MAX_BASE_TITLE_LEN = 200
MAX_CATEGORY_LABEL_LEN = 80
MAX_GAME_NAME_LEN = 120
MAX_TEMPLATE_LEN = 300
TWITCH_TITLE_MAX_LEN = 140
YOUTUBE_TITLE_MAX_LEN = 100
PINNED_COMMENT_MAX_LEN = 500
AUTO_PIN_DELAY_DEFAULT = 5
AUTO_PIN_DELAY_MIN = 0
AUTO_PIN_DELAY_MAX = 60
PIN_404_RETRY_DELAYS = (0.5, 1.0)
MAX_DIAGNOSTICS_ENTRIES = 50

DEFAULT_TEMPLATES = {
    "twitch": "{title}",
    "youtube": "{title}",
    "twitcasting": "{title}",
}

_PINNED_COMMENT_KEYS = frozenset({
    "enabled",
    "selected_preset_id",
    "text",
    "auto_pin_on_stream_start",
    "auto_pin_delay_sec",
})

_LOCK = threading.RLock()


class StreamPrepValidationError(ValueError):
    """配信準備ボード設定・入力の検証エラー。"""


def _default_pinned_comment() -> dict[str, Any]:
    return {
        "enabled": False,
        "selected_preset_id": "",
        "text": "",
        "auto_pin_on_stream_start": False,
        "auto_pin_delay_sec": AUTO_PIN_DELAY_DEFAULT,
    }


def _default_config() -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "presets": [],
        "templates": dict(DEFAULT_TEMPLATES),
        "recent_categories": [],
        "pinned_comment_presets": [],
        "pinned_comment": _default_pinned_comment(),
    }


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _safe_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        s = value.strip()
        if s and (s.isdigit() or (s.startswith("-") and s[1:].isdigit())):
            try:
                return int(s)
            except ValueError:
                return default
    return default


def _check_clean_str(value: Any, field_name: str, *, max_len: int, allow_empty: bool = True) -> str:
    if not isinstance(value, str):
        raise StreamPrepValidationError(f"{field_name} は文字列で指定してください。")
    cleaned = value.strip()
    if _CONTROL_CHAR_RE.search(cleaned):
        raise StreamPrepValidationError(f"{field_name} に制御文字は使用できません。")
    if not allow_empty and not cleaned:
        raise StreamPrepValidationError(f"{field_name} を入力してください。")
    if len(cleaned) > max_len:
        raise StreamPrepValidationError(f"{field_name} は {max_len} 文字以内で指定してください。")
    return cleaned


def _check_pinned_text(
    value: Any,
    field_name: str,
    *,
    max_len: int = PINNED_COMMENT_MAX_LEN,
    allow_empty: bool = True,
) -> str:
    """固定コメント系の文字列検証（裁定: プレーンテキスト・改行と制御文字をトリム前に拒否）。"""
    if not isinstance(value, str):
        raise StreamPrepValidationError(f"{field_name} は文字列で指定してください。")
    if _CONTROL_CHAR_RE.search(value):
        raise StreamPrepValidationError(f"{field_name} に改行や制御文字は使用できません。")
    cleaned = value.strip()
    if not allow_empty and not cleaned:
        raise StreamPrepValidationError(f"{field_name} を入力してください。")
    if len(cleaned) > max_len:
        raise StreamPrepValidationError(f"{field_name} は {max_len} 文字以内で指定してください。")
    return cleaned


def validate_pinned_comment_preset(raw: Any, idx: int = 0) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise StreamPrepValidationError(f"pinned_comment_presets[{idx}] はオブジェクトで指定してください。")
    raw_id = raw.get("id")
    if (
        not isinstance(raw_id, str)
        or _CONTROL_CHAR_RE.search(raw_id)
        or not _PRESET_ID_RE.fullmatch(raw_id.strip())
    ):
        raise StreamPrepValidationError(
            f"pinned_comment_presets[{idx}].id は 1〜64 文字の英数字・ハイフン・アンダースコアで指定してください。"
        )
    preset_id = raw_id.strip()
    label = _check_pinned_text(
        raw.get("label", ""),
        f"pinned_comment_presets[{idx}].label",
        max_len=MAX_LABEL_LEN,
        allow_empty=False,
    )
    body = _check_pinned_text(
        raw.get("body", ""),
        f"pinned_comment_presets[{idx}].body",
        max_len=PINNED_COMMENT_MAX_LEN,
        allow_empty=False,
    )
    return {
        "id": preset_id,
        "label": label,
        "body": body,
    }


def validate_pinned_comment_presets(raw: Any) -> list[dict[str, str]]:
    if not isinstance(raw, list):
        raise StreamPrepValidationError("pinned_comment_presets は配列で指定してください。")
    if len(raw) > MAX_PINNED_PRESETS:
        raise StreamPrepValidationError(
            f"pinned_comment_presets は最大 {MAX_PINNED_PRESETS} 件まで保存できます。"
        )
    seen_ids: set[str] = set()
    validated: list[dict[str, str]] = []
    for idx, item in enumerate(raw):
        p = validate_pinned_comment_preset(item, idx)
        if p["id"] in seen_ids:
            raise StreamPrepValidationError(f"pinned_comment_presets の id '{p['id']}' が重複しています。")
        seen_ids.add(p["id"])
        validated.append(p)
    return validated


def validate_pinned_comment_updates(raw: Any) -> dict[str, Any]:
    """pinned_comment の部分／全体更新を厳格検証し、指定されたキーのみの正規化辞書を返す。"""
    if not isinstance(raw, dict):
        raise StreamPrepValidationError("pinned_comment はオブジェクトで指定してください。")
    unknown = [k for k in raw.keys() if k not in _PINNED_COMMENT_KEYS]
    if unknown:
        raise StreamPrepValidationError(
            f"pinned_comment に未対応のキーが含まれています: {', '.join(unknown)}"
        )
    out: dict[str, Any] = {}
    if "enabled" in raw:
        val = raw["enabled"]
        if not isinstance(val, bool):
            raise StreamPrepValidationError("pinned_comment.enabled は真偽値で指定してください。")
        out["enabled"] = val
    if "auto_pin_on_stream_start" in raw:
        val = raw["auto_pin_on_stream_start"]
        if not isinstance(val, bool):
            raise StreamPrepValidationError(
                "pinned_comment.auto_pin_on_stream_start は真偽値で指定してください。"
            )
        out["auto_pin_on_stream_start"] = val
    if "auto_pin_delay_sec" in raw:
        val = raw["auto_pin_delay_sec"]
        if isinstance(val, bool) or not isinstance(val, int):
            raise StreamPrepValidationError(
                "pinned_comment.auto_pin_delay_sec は整数（0〜60）で指定してください。"
            )
        out["auto_pin_delay_sec"] = max(AUTO_PIN_DELAY_MIN, min(AUTO_PIN_DELAY_MAX, val))
    if "selected_preset_id" in raw:
        val = raw["selected_preset_id"]
        if val is None:
            out["selected_preset_id"] = ""
        else:
            if not isinstance(val, str) or _CONTROL_CHAR_RE.search(val):
                raise StreamPrepValidationError(
                    "pinned_comment.selected_preset_id は制御文字を含まない文字列で指定してください。"
                )
            sid = val.strip()
            if sid and not _PRESET_ID_RE.fullmatch(sid):
                raise StreamPrepValidationError(
                    "pinned_comment.selected_preset_id の形式が不正です。"
                )
            out["selected_preset_id"] = sid
    if "text" in raw:
        val = raw["text"]
        if val is None:
            out["text"] = ""
        else:
            out["text"] = _check_pinned_text(
                val,
                "pinned_comment.text",
                max_len=PINNED_COMMENT_MAX_LEN,
                allow_empty=True,
            )
    return out


def normalize_end_time(value: Any) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise StreamPrepValidationError("end_time は文字列で指定してください。")
    cleaned = value.strip()
    if not cleaned:
        return ""
    if not _TIME_HHMM_RE.fullmatch(cleaned):
        raise StreamPrepValidationError("end_time は HH:MM 形式（00:00〜23:59）または空文字で指定してください。")
    return cleaned


def _validate_twitch_category(raw: Any, field_prefix: str = "twitch_category") -> dict[str, str] | None:
    if raw is None or raw == {}:
        return None
    if not isinstance(raw, dict):
        raise StreamPrepValidationError(f"{field_prefix} はオブジェクトで指定してください。")
    raw_gid = raw.get("game_id", "")
    raw_gname = raw.get("game_name", "")
    if raw_gid is None:
        raw_gid = ""
    if raw_gname is None:
        raw_gname = ""
    if not isinstance(raw_gid, str) or not isinstance(raw_gname, str):
        raise StreamPrepValidationError(f"{field_prefix}.game_id / game_name は文字列で指定してください。")
    gid = raw_gid.strip()
    gname = raw_gname.strip()
    if not gid and not gname:
        return None
    if not gid or not _DIGITS_RE.fullmatch(gid):
        raise StreamPrepValidationError(f"{field_prefix}.game_id は ASCII 数字で指定してください。")
    if _CONTROL_CHAR_RE.search(gname):
        raise StreamPrepValidationError(f"{field_prefix}.game_name に制御文字は使用できません。")
    if len(gname) > MAX_GAME_NAME_LEN:
        raise StreamPrepValidationError(f"{field_prefix}.game_name は {MAX_GAME_NAME_LEN} 文字以内で指定してください。")
    return {"game_id": gid, "game_name": gname}


def _validate_youtube_category_id(raw: Any, field_name: str = "youtube_category_id") -> str:
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise StreamPrepValidationError(f"{field_name} は文字列で指定してください。")
    cleaned = raw.strip()
    if not cleaned:
        return ""
    if cleaned not in ALLOWED_YOUTUBE_CATEGORY_IDS:
        raise StreamPrepValidationError(f"{field_name} の値 '{cleaned}' は対応していないカテゴリ ID です。")
    return cleaned


def validate_preset(raw: Any, idx: int = 0) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise StreamPrepValidationError(f"presets[{idx}] はオブジェクトで指定してください。")
    raw_id = raw.get("id")
    if not isinstance(raw_id, str) or not _PRESET_ID_RE.fullmatch(raw_id.strip()):
        raise StreamPrepValidationError(
            f"presets[{idx}].id は 1〜64 文字の英数字・ハイフン・アンダースコアで指定してください。"
        )
    preset_id = raw_id.strip()
    label = _check_clean_str(raw.get("label", ""), f"presets[{idx}].label", max_len=MAX_LABEL_LEN, allow_empty=False)
    base_title = _check_clean_str(
        raw.get("base_title", ""), f"presets[{idx}].base_title", max_len=MAX_BASE_TITLE_LEN, allow_empty=True
    )
    category_label = _check_clean_str(
        raw.get("category_label", ""),
        f"presets[{idx}].category_label",
        max_len=MAX_CATEGORY_LABEL_LEN,
        allow_empty=True,
    )
    twitch_cat = _validate_twitch_category(raw.get("twitch_category"), f"presets[{idx}].twitch_category")
    yt_cat_id = _validate_youtube_category_id(raw.get("youtube_category_id", ""), f"presets[{idx}].youtube_category_id")
    return {
        "id": preset_id,
        "label": label,
        "base_title": base_title,
        "category_label": category_label,
        "twitch_category": twitch_cat,
        "youtube_category_id": yt_cat_id,
    }


def validate_templates(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise StreamPrepValidationError("templates はオブジェクトで指定してください。")
    result = dict(DEFAULT_TEMPLATES)
    for k, v in raw.items():
        if k not in PLATFORMS:
            raise StreamPrepValidationError(f"templates に未対応のプラットフォーム '{k}' が含まれています。")
        if not isinstance(v, str):
            raise StreamPrepValidationError(f"templates.{k} は文字列で指定してください。")
        if _CONTROL_CHAR_RE.search(v):
            raise StreamPrepValidationError(f"templates.{k} に改行や制御文字は使用できません。")
        if len(v) > MAX_TEMPLATE_LEN:
            raise StreamPrepValidationError(f"templates.{k} は {MAX_TEMPLATE_LEN} 文字以内で指定してください。")
        result[k] = v
    return result


def validate_recent_categories(raw: Any) -> list[dict[str, str]]:
    if not isinstance(raw, list):
        raise StreamPrepValidationError("recent_categories は配列で指定してください。")
    seen: set[str] = set()
    cleaned: list[dict[str, str]] = []
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            raise StreamPrepValidationError(f"recent_categories[{idx}] はオブジェクトで指定してください。")
        cat = _validate_twitch_category(item, f"recent_categories[{idx}]")
        if cat is None:
            raise StreamPrepValidationError(f"recent_categories[{idx}].game_id を指定してください。")
        if cat["game_id"] in seen:
            continue
        seen.add(cat["game_id"])
        last_used = item.get("last_used_at", "")
        if not isinstance(last_used, str) or _CONTROL_CHAR_RE.search(last_used):
            last_used = ""
        cleaned.append({
            "game_id": cat["game_id"],
            "game_name": cat["game_name"],
            "last_used_at": last_used.strip()[:64],
        })
        if len(cleaned) >= MAX_RECENT_CATEGORIES:
            break
    return cleaned


def _sanitize_loaded_data(raw: dict[str, Any]) -> dict[str, Any]:
    """ディスク読込時の要素単位サニタイズ（T4: 壊れた要素だけ落とし全体を落とさない）。"""
    out = _default_config()

    raw_presets = raw.get("presets")
    if isinstance(raw_presets, list):
        seen_ids: set[str] = set()
        for idx, item in enumerate(raw_presets):
            if len(out["presets"]) >= MAX_PRESETS:
                break
            try:
                p = validate_preset(item, idx)
            except StreamPrepValidationError:
                continue
            if p["id"] in seen_ids:
                continue
            seen_ids.add(p["id"])
            out["presets"].append(p)

    raw_templates = raw.get("templates")
    if isinstance(raw_templates, dict):
        for plat in PLATFORMS:
            val = raw_templates.get(plat)
            if isinstance(val, str) and not _CONTROL_CHAR_RE.search(val) and len(val) <= MAX_TEMPLATE_LEN:
                out["templates"][plat] = val

    raw_recent = raw.get("recent_categories")
    if isinstance(raw_recent, list):
        seen_gids: set[str] = set()
        for idx, item in enumerate(raw_recent):
            if len(out["recent_categories"]) >= MAX_RECENT_CATEGORIES:
                break
            if not isinstance(item, dict):
                continue
            try:
                cat = _validate_twitch_category(item, f"recent_categories[{idx}]")
            except StreamPrepValidationError:
                continue
            if not cat or cat["game_id"] in seen_gids:
                continue
            seen_gids.add(cat["game_id"])
            last_used = item.get("last_used_at", "")
            if not isinstance(last_used, str) or _CONTROL_CHAR_RE.search(last_used):
                last_used = ""
            out["recent_categories"].append({
                "game_id": cat["game_id"],
                "game_name": cat["game_name"],
                "last_used_at": last_used.strip()[:64],
            })

    raw_pinned_presets = raw.get("pinned_comment_presets")
    if isinstance(raw_pinned_presets, list):
        seen_pin_ids: set[str] = set()
        for idx, item in enumerate(raw_pinned_presets):
            if len(out["pinned_comment_presets"]) >= MAX_PINNED_PRESETS:
                break
            try:
                pp = validate_pinned_comment_preset(item, idx)
            except StreamPrepValidationError:
                continue
            if pp["id"] in seen_pin_ids:
                continue
            seen_pin_ids.add(pp["id"])
            out["pinned_comment_presets"].append(pp)

    valid_pin_ids = {p["id"] for p in out["pinned_comment_presets"]}
    raw_pc = raw.get("pinned_comment")
    if isinstance(raw_pc, dict):
        pc_out = _default_pinned_comment()
        if isinstance(raw_pc.get("enabled"), bool):
            pc_out["enabled"] = raw_pc["enabled"]
        if isinstance(raw_pc.get("auto_pin_on_stream_start"), bool):
            pc_out["auto_pin_on_stream_start"] = raw_pc["auto_pin_on_stream_start"]
        raw_delay = raw_pc.get("auto_pin_delay_sec")
        if isinstance(raw_delay, int) and not isinstance(raw_delay, bool):
            pc_out["auto_pin_delay_sec"] = max(AUTO_PIN_DELAY_MIN, min(AUTO_PIN_DELAY_MAX, raw_delay))
        raw_text = raw_pc.get("text")
        if isinstance(raw_text, str) and not _CONTROL_CHAR_RE.search(raw_text):
            cleaned_text = raw_text.strip()
            if len(cleaned_text) <= PINNED_COMMENT_MAX_LEN:
                pc_out["text"] = cleaned_text
        raw_sid = raw_pc.get("selected_preset_id")
        if isinstance(raw_sid, str) and not _CONTROL_CHAR_RE.search(raw_sid):
            sid = raw_sid.strip()
            if sid and sid in valid_pin_ids:
                pc_out["selected_preset_id"] = sid
        out["pinned_comment"] = pc_out

    return out


def _backup_corrupt_file(file_path: str) -> str:
    corrupt_path = f"{file_path}.corrupt.{int(time.time())}"
    try:
        os.replace(file_path, corrupt_path)
        print(
            f"[stream_prep] 破損した設定ファイルを退避しました: {corrupt_path}",
            file=sys.stderr,
        )
        return corrupt_path
    except OSError as exc:
        print(
            f"[stream_prep] 破損した設定ファイルの退避に失敗しました ({exc})",
            file=sys.stderr,
        )
        return ""


def _load_unlocked(file_path: str) -> tuple[dict[str, Any], bool, str]:
    """ロック保持中に読み込む。(data, corrupt_recovered, corrupt_message) を返す。"""
    if not os.path.exists(file_path):
        return _default_config(), False, ""
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception as exc:
        print(
            f"[stream_prep] 設定ファイルの読み込みに失敗しました ({exc})",
            file=sys.stderr,
        )
        _backup_corrupt_file(file_path)
        return _default_config(), True, "配信準備設定ファイルが破損していたため退避し、初期状態で復帰しました。"
    if not isinstance(raw, dict):
        print(
            "[stream_prep] 設定ファイルのルートが JSON オブジェクトではありません",
            file=sys.stderr,
        )
        _backup_corrupt_file(file_path)
        return _default_config(), True, "配信準備設定ファイルの形式が不正だったため退避し、初期状態で復帰しました。"
    return _sanitize_loaded_data(raw), False, ""


def _save_unlocked(file_path: str, data: dict[str, Any]) -> None:
    parent = os.path.dirname(os.path.abspath(file_path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".stream_prep.", suffix=".tmp", dir=parent)
    try:
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        os.replace(tmp_path, file_path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        except OSError:
            pass
        raise


def load_stream_prep_config(file_path: str | None = None) -> tuple[dict[str, Any], bool, str]:
    """設定を読み込む（未存在時は副作用書込せず既定値を返す）。"""
    target = file_path or STREAM_PREP_FILE
    with _LOCK:
        data, corrupt_recovered, corrupt_message = _load_unlocked(target)
        return copy.deepcopy(data), corrupt_recovered, corrupt_message


def update_stream_prep_config(
    updates: dict[str, Any],
    file_path: str | None = None,
) -> dict[str, Any]:
    """複数設定キー（presets / templates / recent_categories / pinned_comment_presets / pinned_comment）を
    単一ロック内で原子検証・保存する（ST-4）。"""
    if not isinstance(updates, dict):
        raise StreamPrepValidationError("リクエストボディは JSON オブジェクトで指定してください。")
    allowed_keys = frozenset({
        "presets",
        "templates",
        "recent_categories",
        "pinned_comment_presets",
        "pinned_comment",
    })
    unknown = [k for k in updates.keys() if k not in allowed_keys]
    if unknown:
        raise StreamPrepValidationError(f"未対応の設定キーが含まれています: {', '.join(unknown)}")
    if not updates:
        raise StreamPrepValidationError("更新する項目を 1 つ以上指定してください。")

    # 先に全フィールドを検証（検証失敗時は一切ファイルへ触らない: T7/ST-4）
    validated_presets: list[dict[str, Any]] | None = None
    if "presets" in updates:
        raw_presets = updates["presets"]
        if not isinstance(raw_presets, list):
            raise StreamPrepValidationError("presets は配列で指定してください。")
        if len(raw_presets) > MAX_PRESETS:
            raise StreamPrepValidationError(f"presets は最大 {MAX_PRESETS} 件まで保存できます。")
        seen_ids: set[str] = set()
        validated_presets = []
        for idx, item in enumerate(raw_presets):
            p = validate_preset(item, idx)
            if p["id"] in seen_ids:
                raise StreamPrepValidationError(f"presets の id '{p['id']}' が重複しています。")
            seen_ids.add(p["id"])
            validated_presets.append(p)

    validated_templates: dict[str, str] | None = None
    if "templates" in updates:
        validated_templates = validate_templates(updates["templates"])

    validated_recent: list[dict[str, str]] | None = None
    if "recent_categories" in updates:
        validated_recent = validate_recent_categories(updates["recent_categories"])

    validated_pinned_presets: list[dict[str, str]] | None = None
    if "pinned_comment_presets" in updates:
        validated_pinned_presets = validate_pinned_comment_presets(updates["pinned_comment_presets"])

    validated_pinned_comment: dict[str, Any] | None = None
    if "pinned_comment" in updates:
        validated_pinned_comment = validate_pinned_comment_updates(updates["pinned_comment"])

    target = file_path or STREAM_PREP_FILE
    with _LOCK:
        current, _, _ = _load_unlocked(target)
        if validated_presets is not None:
            current["presets"] = validated_presets
        if validated_templates is not None:
            # 既存テンプレートへキー単位マージ（部分更新でも未指定プラットフォームを消さない）
            merged_templates = dict(current.get("templates") or DEFAULT_TEMPLATES)
            for plat in PLATFORMS:
                if plat in updates["templates"]:
                    merged_templates[plat] = validated_templates[plat]
            current["templates"] = merged_templates
        if validated_recent is not None:
            current["recent_categories"] = validated_recent
        if validated_pinned_presets is not None:
            current["pinned_comment_presets"] = validated_pinned_presets
        if validated_pinned_comment is not None:
            merged_pc = dict(_default_pinned_comment())
            if isinstance(current.get("pinned_comment"), dict):
                merged_pc.update(current["pinned_comment"])
            merged_pc.update(validated_pinned_comment)
            current["pinned_comment"] = merged_pc
        # 存在しない selected_preset_id は空文字へサニタイズ（全体を落とさない）
        valid_pin_ids = {p["id"] for p in current.get("pinned_comment_presets", [])}
        pc_cur = current.get("pinned_comment")
        if isinstance(pc_cur, dict):
            sid = pc_cur.get("selected_preset_id", "")
            if sid and sid not in valid_pin_ids:
                pc_cur["selected_preset_id"] = ""
        current["schema_version"] = SCHEMA_VERSION
        _save_unlocked(target, current)
        result = copy.deepcopy(current)

    if file_path is None and ("pinned_comment" in updates or "pinned_comment_presets" in updates):
        _AUTO_PIN_WORKER.on_config_updated(result)
    return result


def record_recent_category(
    game_id: Any,
    game_name: Any,
    file_path: str | None = None,
) -> bool:
    """Twitch カテゴリ適用成功時の履歴記録（fail-open 用）。"""
    try:
        cat = _validate_twitch_category({"game_id": game_id, "game_name": game_name}, "recent_category")
        if cat is None:
            return False
    except StreamPrepValidationError:
        return False

    target = file_path or STREAM_PREP_FILE
    with _LOCK:
        current, _, _ = _load_unlocked(target)
        existing = [
            item for item in current.get("recent_categories", [])
            if item.get("game_id") != cat["game_id"]
        ]
        entry = {
            "game_id": cat["game_id"],
            "game_name": cat["game_name"],
            "last_used_at": _utc_now_iso(),
        }
        current["recent_categories"] = [entry] + existing[: MAX_RECENT_CATEGORIES - 1]
        current["schema_version"] = SCHEMA_VERSION
        _save_unlocked(target, current)
        return True


def resolve_category_text(
    category_label: str = "",
    twitch_game_name: str = "",
    youtube_category_id: str = "",
) -> str:
    """{category} プレースホルダーの解決優先順位:
    category_label -> twitch_category.game_name -> YOUTUBE_CATEGORY_TITLES[youtube_category_id] -> ""
    """
    label = (category_label or "").strip()
    if label:
        return label
    tw = (twitch_game_name or "").strip()
    if tw:
        return tw
    yt_id = (youtube_category_id or "").strip()
    if yt_id and yt_id in YOUTUBE_CATEGORY_TITLES:
        return YOUTUBE_CATEGORY_TITLES[yt_id]
    return ""


def expand_template(template: str, context: dict[str, str]) -> str:
    """4 種プレースホルダーの 1 パス単純置換（再展開なし、未知プレースホルダー維持）。"""
    tpl = template if isinstance(template, str) else ""

    def _replace(match: re.Match[str]) -> str:
        key = match.group(1)
        val = context.get(key, "")
        return val if isinstance(val, str) else ""

    return _PLACEHOLDER_RE.sub(_replace, tpl)


def validate_expanded_title(
    platform: str,
    expanded_title: str,
    *,
    template: str = "",
    end_time: str = "",
) -> dict[str, Any]:
    """プラットフォーム別の展開後タイトル制約検証と警告生成。"""
    title = expanded_title.strip() if isinstance(expanded_title, str) else ""
    errors: list[str] = []
    warnings: list[str] = []

    if _CONTROL_CHAR_RE.search(title):
        errors.append("タイトルに改行や制御文字は使用できません。")

    max_len: int | None = None
    if platform == "twitch":
        max_len = TWITCH_TITLE_MAX_LEN
        if len(title) > TWITCH_TITLE_MAX_LEN:
            errors.append(f"Twitch タイトルは {TWITCH_TITLE_MAX_LEN} 文字以内にしてください（現在 {len(title)} 文字）。")
    elif platform == "youtube":
        max_len = YOUTUBE_TITLE_MAX_LEN
        if len(title) > YOUTUBE_TITLE_MAX_LEN:
            errors.append(f"YouTube タイトルは {YOUTUBE_TITLE_MAX_LEN} 文字以内にしてください（現在 {len(title)} 文字）。")
        if "<" in title or ">" in title:
            errors.append("YouTube タイトルに '<' および '>' は使用できません。")
    elif platform == "twitcasting":
        max_len = None

    if "{end_time}" in (template or "") and not (end_time or "").strip():
        warnings.append("{end_time} が空で展開されます。")

    return {
        "ok": len(errors) == 0,
        "title": title,
        "length": len(title),
        "max_length": max_len,
        "errors": errors,
        "warnings": warnings,
    }


def get_stream_prep_state(
    *,
    stream_prep_file: str | None = None,
    config_loader: Callable[[], dict[str, Any]] | None = None,
    youtube_status_loader: Callable[[], dict[str, Any]] | None = None,
    now_fn: Callable[[], float] | None = None,
) -> dict[str, Any]:
    """3 プラットフォームの非秘密連携状態と配信準備設定を単一レスポンスに集約する（外部 API 未呼出）。"""
    cfg = (config_loader or load_twitch_config)()
    if not isinstance(cfg, dict):
        cfg = {}
    yt = (youtube_status_loader or get_youtube_live_status)()
    if not isinstance(yt, dict):
        yt = {}
    now_ts = float((now_fn or time.time)())

    twitch_linked = bool(cfg.get("client_id") and cfg.get("access_token"))
    yt_linked = bool(yt.get("active"))
    yt_reauth = bool(yt.get("reauth_required"))

    tc_linked = bool(cfg.get("twitcasting_access_token") and cfg.get("twitcasting_user_id"))
    tc_expires_at = _safe_int(cfg.get("twitcasting_token_expires_at"), 0)
    tc_expired = bool(tc_linked and tc_expires_at > 0 and now_ts >= tc_expires_at)

    prep_cfg, corrupt_recovered, corrupt_message = load_stream_prep_config(stream_prep_file)

    platforms = {
        "twitch": {
            "linked": twitch_linked,
            "needs_reauth": False,
            "channel_name": str(cfg.get("channel_name") or ""),
            "broadcaster_id": str(cfg.get("broadcaster_id") or ""),
            "capabilities": {
                "api_title": True,
                "api_category": True,
                "api_broadcast": False,
                "api_pin": True,
                "copy_only": False,
            },
        },
        "youtube": {
            "linked": yt_linked,
            "needs_reauth": yt_reauth,
            "state": str(yt.get("state") or "unconfigured"),
            "channel_title": str(yt.get("channel_title") or ""),
            "stream_selected": bool(yt.get("stream_selected")),
            "selected_stream": yt.get("selected_stream"),
            "last_broadcast": yt.get("last_broadcast"),
            "categories": yt.get("categories") or [dict(c) for c in YOUTUBE_VIDEO_CATEGORIES],
            "capabilities": {
                "api_title": True,
                "api_category": True,
                "api_broadcast": True,
                "api_pin": False,
                "copy_only": False,
            },
        },
        "twitcasting": {
            "linked": tc_linked,
            "needs_reauth": tc_expired,
            "user_id": str(cfg.get("twitcasting_user_id") or ""),
            "token_expires_at": tc_expires_at,
            "capabilities": {
                "api_title": False,
                "api_category": False,
                "api_broadcast": False,
                "api_pin": False,
                "copy_only": True,
            },
        },
    }

    linked_platforms = [p for p in PLATFORMS if platforms[p]["linked"]]

    return {
        "status": "ok",
        "platforms": platforms,
        "linked_platforms": linked_platforms,
        "config": prep_cfg,
        "corrupt_recovered": corrupt_recovered,
        "corrupt_message": corrupt_message,
        "placeholders": list(PLACEHOLDERS),
        "limits": {
            "twitch_title_max": TWITCH_TITLE_MAX_LEN,
            "youtube_title_max": YOUTUBE_TITLE_MAX_LEN,
            "max_presets": MAX_PRESETS,
            "max_recent_categories": MAX_RECENT_CATEGORIES,
            "pinned_comment_max": PINNED_COMMENT_MAX_LEN,
            "max_pinned_presets": MAX_PINNED_PRESETS,
            "auto_pin_delay_min": AUTO_PIN_DELAY_MIN,
            "auto_pin_delay_max": AUTO_PIN_DELAY_MAX,
        },
    }


def _classify_twitch_http_error(code: int, res_data: Any) -> dict[str, Any]:
    msg = ""
    if isinstance(res_data, dict):
        msg = str(res_data.get("message") or res_data.get("error") or "").strip()
    if code == 401:
        return {
            "error_category": "auth_error",
            "error_label": "認証エラー",
            "transient": False,
            "needs_reauth": True,
            "message": msg or "Twitch 認証トークンが無効または期限切れです。再認可してください。",
        }
    if code == 403:
        return {
            "error_category": "insufficient_scope",
            "error_label": "権限不足",
            "transient": False,
            "needs_reauth": True,
            "message": msg or "Twitch の権限（channel:manage:broadcast）が不足しています。再認可してください。",
        }
    if code == 429:
        return {
            "error_category": "rate_limit",
            "error_label": "レート制限",
            "transient": True,
            "needs_reauth": False,
            "message": msg or "Twitch API のレート制限に達しました。しばらくしてから再試行してください。",
        }
    if code == 400:
        return {
            "error_category": "invalid_input",
            "error_label": "入力不正",
            "transient": False,
            "needs_reauth": False,
            "message": msg or "Twitch API に不正な入力が送信されました。",
        }
    if code >= 500 or code == 0:
        return {
            "error_category": "server_error" if code >= 500 else "network",
            "error_label": "一時エラー",
            "transient": True,
            "needs_reauth": False,
            "message": msg or f"Twitch API との通信で一時エラーが発生しました ({code})。",
        }
    return {
        "error_category": "other",
        "error_label": "その他",
        "transient": False,
        "needs_reauth": False,
        "message": msg or f"Twitch 更新に失敗しました ({code})。",
    }


def apply_stream_prep(
    req_data: dict[str, Any],
    *,
    stream_prep_file: str | None = None,
    config_loader: Callable[[], dict[str, Any]] | None = None,
    config_saver: Callable[[dict[str, Any]], Any] | None = None,
    twitch_req_fn: Callable[..., tuple[Any, int]] | None = None,
    broadcaster_resolver: Callable[[str, dict[str, Any]], str | None] | None = None,
    invalidate_twitch_status_cache: Callable[[], None] | None = None,
    youtube_status_loader: Callable[[], dict[str, Any]] | None = None,
    youtube_broadcast_creator: Callable[..., dict[str, Any]] | None = None,
    now_date_fn: Callable[[], str] | None = None,
) -> dict[str, Any]:
    """選択されたプラットフォームに対して一括適用を独立実行する（部分失敗許容）。"""
    if not isinstance(req_data, dict):
        raise StreamPrepValidationError("リクエストボディは JSON オブジェクトで指定してください。")

    raw_targets = req_data.get("targets")
    targets: list[str] = []
    if isinstance(raw_targets, list):
        for t in raw_targets:
            if not isinstance(t, str) or t.strip() not in PLATFORMS:
                raise StreamPrepValidationError(f"targets に不正な値 '{t}' が含まれています。")
            pt = t.strip()
            if pt not in targets:
                targets.append(pt)
    elif isinstance(raw_targets, dict):
        for plat in PLATFORMS:
            val = raw_targets.get(plat)
            if val is None:
                continue
            if not isinstance(val, bool):
                raise StreamPrepValidationError(f"targets.{plat} は真偽値で指定してください。")
            if val:
                targets.append(plat)
    else:
        raise StreamPrepValidationError("targets を指定してください。")

    if not targets:
        raise StreamPrepValidationError("適用対象プラットフォームを 1 つ以上選択してください。")

    base_title = _check_clean_str(req_data.get("base_title", ""), "base_title", max_len=MAX_BASE_TITLE_LEN, allow_empty=True)
    category_label = _check_clean_str(
        req_data.get("category_label", ""), "category_label", max_len=MAX_CATEGORY_LABEL_LEN, allow_empty=True
    )
    end_time = normalize_end_time(req_data.get("end_time", ""))

    raw_date = req_data.get("date")
    if raw_date is not None and raw_date != "":
        date_str = _check_clean_str(raw_date, "date", max_len=32, allow_empty=False)
    else:
        date_str = (now_date_fn or (lambda: datetime.now().strftime("%Y/%m/%d")))()

    prep_cfg, _, _ = load_stream_prep_config(stream_prep_file)
    templates = dict(prep_cfg.get("templates") or DEFAULT_TEMPLATES)
    if "templates" in req_data and req_data["templates"] is not None:
        override_tpl = validate_templates(req_data["templates"])
        for plat in PLATFORMS:
            if plat in req_data["templates"]:
                templates[plat] = override_tpl[plat]

    raw_twitch = req_data.get("twitch")
    if raw_twitch is None:
        tw_input = {}
    elif isinstance(raw_twitch, dict):
        tw_input = raw_twitch
    else:
        raise StreamPrepValidationError("twitch はオブジェクトで指定してください。")

    raw_youtube = req_data.get("youtube")
    if raw_youtube is None:
        yt_input = {}
    elif isinstance(raw_youtube, dict):
        yt_input = raw_youtube
    else:
        raise StreamPrepValidationError("youtube はオブジェクトで指定してください。")

    tw_game_id = ""
    tw_game_name = ""
    if "game_id" in tw_input and tw_input.get("game_id") is not None:
        raw_gid = tw_input.get("game_id")
        if not isinstance(raw_gid, str):
            raise StreamPrepValidationError("twitch.game_id は文字列で指定してください。")
        tw_game_id = raw_gid.strip()
        if tw_game_id and not _DIGITS_RE.fullmatch(tw_game_id):
            raise StreamPrepValidationError("twitch.game_id は ASCII 数字で指定してください。")
    if "game_name" in tw_input and tw_input.get("game_name") is not None:
        tw_game_name = _check_clean_str(tw_input.get("game_name"), "twitch.game_name", max_len=MAX_GAME_NAME_LEN, allow_empty=True)

    yt_category_id = _validate_youtube_category_id(yt_input.get("category_id", ""), "youtube.category_id")
    yt_privacy_present = "privacy_status" in yt_input or "privacyStatus" in yt_input
    raw_yt_privacy = yt_input.get("privacy_status", yt_input.get("privacyStatus", "public"))
    if not isinstance(raw_yt_privacy, str) or raw_yt_privacy.strip().lower() not in ALLOWED_PRIVACY_STATUSES:
        raise StreamPrepValidationError("youtube.privacy_status は public / unlisted / private で指定してください。")
    yt_privacy = raw_yt_privacy.strip().lower()

    raw_yt_desc = yt_input.get("description", "")
    if raw_yt_desc is None:
        raw_yt_desc = ""
    if not isinstance(raw_yt_desc, str):
        raise StreamPrepValidationError("youtube.description は文字列で指定してください。")
    yt_description = raw_yt_desc

    category_text = resolve_category_text(category_label, tw_game_name, yt_category_id)
    context = {
        "title": base_title,
        "category": category_text,
        "end_time": end_time,
        "date": date_str,
    }

    load_cfg = config_loader or load_twitch_config
    save_cfg = config_saver or save_twitch_config
    tw_req = twitch_req_fn or twitch_request
    tw_resolve_bid = broadcaster_resolver or get_broadcaster_id_by_login
    yt_status_fn = youtube_status_loader or get_youtube_live_status
    yt_create_fn = youtube_broadcast_creator or yt_create_and_bind_broadcast

    results: dict[str, dict[str, Any]] = {}

    # 1) Twitch 適用
    if "twitch" in targets:
        tw_title = expand_template(templates["twitch"], context).strip()
        tw_check = validate_expanded_title("twitch", tw_title, template=templates["twitch"], end_time=end_time)
        cfg = load_cfg()
        tw_linked = bool(cfg.get("client_id") and cfg.get("access_token"))
        if not tw_linked:
            results["twitch"] = {
                "status": "error",
                "error_category": "not_linked",
                "error_label": "未連携",
                "transient": False,
                "needs_reauth": False,
                "message": "Twitch が未連携のため更新できません。",
                "expanded_title": tw_title,
            }
        elif not tw_check["ok"]:
            results["twitch"] = {
                "status": "error",
                "error_category": "invalid_input",
                "error_label": "入力不正",
                "transient": False,
                "needs_reauth": False,
                "message": " ".join(tw_check["errors"]),
                "expanded_title": tw_title,
            }
        elif not tw_title and not tw_game_id:
            results["twitch"] = {
                "status": "error",
                "error_category": "invalid_input",
                "error_label": "入力不正",
                "transient": False,
                "needs_reauth": False,
                "message": "Twitch に適用するタイトルまたはカテゴリを指定してください。",
                "expanded_title": tw_title,
            }
        else:
            try:
                b_id = cfg.get("broadcaster_id")
                if not b_id and cfg.get("channel_name"):
                    b_id = tw_resolve_bid(cfg["channel_name"], cfg)
                    if b_id:
                        cfg["broadcaster_id"] = b_id
                        save_cfg({"broadcaster_id": b_id})
                if not b_id:
                    results["twitch"] = {
                        "status": "error",
                        "error_category": "auth_error",
                        "error_label": "設定不足",
                        "transient": False,
                        "needs_reauth": True,
                        "message": "Twitch の broadcaster_id を取得できませんでした。外部連携タブで再確認してください。",
                        "expanded_title": tw_title,
                    }
                else:
                    patch_body: dict[str, str] = {}
                    if tw_title:
                        patch_body["title"] = tw_title
                    if tw_game_id:
                        patch_body["game_id"] = tw_game_id
                    res_data, code = tw_req(
                        f"channels?broadcaster_id={b_id}",
                        method="PATCH",
                        body=patch_body,
                        config=cfg,
                    )
                    if code in (200, 204):
                        if invalidate_twitch_status_cache is not None:
                            try:
                                invalidate_twitch_status_cache()
                            except Exception:
                                pass
                        latest = None
                        try:
                            fresh_cfg = load_cfg()
                            c_data, _ = tw_req(f"channels?broadcaster_id={b_id}", "GET", config=fresh_cfg)
                            if isinstance(c_data, dict) and c_data.get("data"):
                                latest = c_data["data"][0]
                        except Exception:
                            latest = None
                        rec_gid = (latest or {}).get("game_id") or tw_game_id
                        rec_gname = (latest or {}).get("game_name") or tw_game_name
                        if rec_gid:
                            try:
                                record_recent_category(rec_gid, rec_gname, file_path=stream_prep_file)
                            except Exception as rec_exc:
                                print(
                                    f"[stream_prep] カテゴリ履歴の記録に失敗しました (継続): {rec_exc}",
                                    file=sys.stderr,
                                )
                        results["twitch"] = {
                            "status": "ok",
                            "expanded_title": tw_title,
                            "game_id": str(rec_gid or ""),
                            "game_name": str(rec_gname or ""),
                            "channel_info": latest,
                            "warnings": tw_check["warnings"],
                            "message": "Twitch の配信情報を更新しました。",
                        }
                    else:
                        err = _classify_twitch_http_error(int(code or 0), res_data)
                        err["status"] = "error"
                        err["expanded_title"] = tw_title
                        results["twitch"] = err
            except Exception as exc:
                results["twitch"] = {
                    "status": "error",
                    "error_category": "network",
                    "error_label": "一時エラー",
                    "transient": True,
                    "needs_reauth": False,
                    "message": f"Twitch 更新中に通信エラーが発生しました ({type(exc).__name__})。",
                    "expanded_title": tw_title,
                }

    # 2) YouTube Live 枠作成
    if "youtube" in targets:
        yt_title = expand_template(templates["youtube"], context).strip()
        yt_check = validate_expanded_title("youtube", yt_title, template=templates["youtube"], end_time=end_time)
        yt_status = yt_status_fn()
        if not yt_status.get("active"):
            needs_reauth = bool(yt_status.get("reauth_required"))
            results["youtube"] = {
                "status": "error",
                "error_category": "auth_expired" if needs_reauth else "not_linked",
                "error_label": "認証失効" if needs_reauth else "未連携",
                "transient": False,
                "needs_reauth": needs_reauth,
                "message": "YouTube Live の再認可が必要です。" if needs_reauth else "YouTube Live が未連携です。",
                "expanded_title": yt_title,
            }
        elif not yt_title:
            results["youtube"] = {
                "status": "error",
                "error_category": "invalid_input",
                "error_label": "入力不正",
                "transient": False,
                "needs_reauth": False,
                "message": "YouTube 枠作成にはタイトルが必須です。",
                "expanded_title": yt_title,
            }
        elif not yt_check["ok"]:
            results["youtube"] = {
                "status": "error",
                "error_category": "invalid_input",
                "error_label": "入力不正",
                "transient": False,
                "needs_reauth": False,
                "message": " ".join(yt_check["errors"]),
                "expanded_title": yt_title,
            }
        else:
            try:
                broadcast = yt_create_fn(
                    yt_title,
                    yt_description,
                    yt_privacy,
                    yt_category_id or None,
                    privacy_key_present=yt_privacy_present,
                )
                warnings = list(yt_check["warnings"])
                if isinstance(broadcast, dict):
                    raw_warnings = broadcast.pop("warnings", [])
                    if isinstance(raw_warnings, list):
                        warnings.extend(raw_warnings)
                watch_url = str((broadcast or {}).get("watch_url") or "")
                results["youtube"] = {
                    "status": "ok",
                    "expanded_title": yt_title,
                    "broadcast": broadcast,
                    "broadcast_url": watch_url,
                    "warnings": warnings,
                    "message": "YouTube Live 枠を作成しました。",
                }
            except YouTubeLiveApiError as exc:
                transient = bool(
                    exc.status_code in (429, 500, 502, 503, 504)
                    or exc.category == "quota_exceeded"
                )
                results["youtube"] = {
                    "status": "error",
                    "error_category": exc.category,
                    "error_label": exc.label,
                    "reason": exc.reason,
                    "transient": transient,
                    "needs_reauth": exc.category == "auth_expired",
                    "message": exc.message,
                    "expanded_title": yt_title,
                }
            except Exception as exc:
                results["youtube"] = {
                    "status": "error",
                    "error_category": "other",
                    "error_label": YT_ERROR_CATEGORY_LABELS.get("other", "その他"),
                    "transient": True,
                    "needs_reauth": False,
                    "message": f"YouTube 枠作成中にエラーが発生しました ({type(exc).__name__})。",
                    "expanded_title": yt_title,
                }

    # 3) ツイキャスライブ（コピー支援専用）
    if "twitcasting" in targets:
        tc_title = expand_template(templates["twitcasting"], context).strip()
        results["twitcasting"] = {
            "status": "skipped",
            "copy_only": True,
            "expanded_title": tc_title,
            "message": "ツイキャスは API 設定非対応のため、展開文面をコピーして配信設定ページへ貼り付けてください。",
        }

    statuses = [r.get("status") for r in results.values()]
    has_ok = "ok" in statuses
    has_err = "error" in statuses
    if has_err and has_ok:
        overall = "partial"
    elif has_err:
        overall = "error"
    else:
        overall = "ok"

    return {
        "status": overall,
        "results": results,
    }


# =============================================================================
# Phase 2: Twitch 固定コメント（2 段階投稿＆無期限ピン留め・OBS 連動自動送信・診断ログ）
# =============================================================================

def _classify_twitch_pinned_error(
    code: int,
    res_data: Any,
    *,
    phase: str = "send",
    missing_optional_scopes: list[str] | None = None,
) -> dict[str, Any]:
    """Twitch Chat / Pins API 向けの T6 エラー分類。

    Chat / Pins API はスコープ不足時に 403 ではなく 401 (メッセージに "scope" を含む)
    を返すため、一般トークン失効 (auth_error) と明確に区別する。
    """
    msg = ""
    if isinstance(res_data, dict):
        msg = str(res_data.get("message") or res_data.get("error") or "").strip()
    lower_msg = msg.lower()

    if code == 401:
        if "scope" in lower_msg or (missing_optional_scopes and len(missing_optional_scopes) > 0):
            return {
                "error_category": "insufficient_scope",
                "error_label": "権限不足",
                "transient": False,
                "needs_reauth": True,
                "missing_optional_scopes": list(missing_optional_scopes or OPTIONAL_PINNED_COMMENT_SCOPES),
                "message": (
                    "固定コメントの投稿・ピン留めに必要な Twitch 権限"
                    "（user:write:chat / moderator:manage:chat_messages）が不足しています。"
                    "配信準備ボードから Twitch を再認可してください。"
                ),
            }
        return {
            "error_category": "auth_error",
            "error_label": "認証エラー",
            "transient": False,
            "needs_reauth": True,
            "message": msg or "Twitch 認証トークンが無効または期限切れです。再認可してください。",
        }
    if code == 403:
        return {
            "error_category": "forbidden",
            "error_label": "権限なし",
            "transient": False,
            "needs_reauth": False,
            "message": msg or "このチャンネルで固定コメントを操作する権限がありません。",
        }
    if code == 404:
        if phase == "pin":
            return {
                "error_category": "pin_not_found",
                "error_label": "反映待ちエラー",
                "transient": True,
                "needs_reauth": False,
                "message": (
                    "チャット投稿は完了しましたが、Twitch 側へのメッセージ反映が間に合わずピン留めに失敗しました。"
                    "「ピン留めのみ再試行」をお試しください。"
                ),
            }
        return {
            "error_category": "not_found",
            "error_label": "対象なし",
            "transient": False,
            "needs_reauth": False,
            "message": msg or "指定された対象が Twitch 側で見つかりませんでした。",
        }
    if code in (400, 422):
        return {
            "error_category": "invalid_input",
            "error_label": "入力不正",
            "transient": False,
            "needs_reauth": False,
            "message": msg or "固定コメントの入力内容が Twitch API の制約を満たしていません。",
        }
    if code == 429:
        return {
            "error_category": "rate_limit",
            "error_label": "レート制限",
            "transient": True,
            "needs_reauth": False,
            "message": msg or "Twitch API のレート制限に達しました。しばらくしてから再試行してください。",
        }
    if code >= 500 or code == 0:
        return {
            "error_category": "server_error" if code >= 500 else "network",
            "error_label": "一時エラー",
            "transient": True,
            "needs_reauth": False,
            "message": msg or f"Twitch API との通信で一時エラーが発生しました ({code})。",
        }
    return {
        "error_category": "other",
        "error_label": "その他",
        "transient": False,
        "needs_reauth": False,
        "message": msg or f"Twitch 固定コメント操作に失敗しました ({code})。",
    }


def _resolve_twitch_actor_ids(
    cfg: dict[str, Any],
    *,
    config_saver: Callable[[dict[str, Any]], Any],
    broadcaster_resolver: Callable[[str, dict[str, Any]], str | None],
    validate_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> tuple[str, str]:
    """Twitch の broadcaster_id / actor_id (= sender_id = moderator_id) を解決する。"""
    b_id = str(cfg.get("broadcaster_id") or "").strip()
    if b_id:
        return b_id, b_id

    if validate_fn is not None:
        try:
            t_info = validate_fn(cfg)
            if isinstance(t_info, dict) and t_info.get("valid") and t_info.get("user_id"):
                b_id = str(t_info["user_id"]).strip()
        except Exception:
            b_id = ""

    if not b_id and cfg.get("channel_name"):
        try:
            resolved = broadcaster_resolver(str(cfg["channel_name"]), cfg)
            if resolved:
                b_id = str(resolved).strip()
        except Exception:
            b_id = ""

    if b_id:
        cfg["broadcaster_id"] = b_id
        try:
            config_saver({"broadcaster_id": b_id})
        except Exception as exc:
            print(f"[stream_prep] broadcaster_id の保存に失敗しました (継続): {exc}", file=sys.stderr)
    return b_id, b_id


def _pin_message_with_retry(
    broadcaster_id: str,
    moderator_id: str,
    message_id: str,
    *,
    config: dict[str, Any],
    twitch_req_fn: Callable[..., tuple[Any, int]],
    retry_delays: tuple[float, ...] = PIN_404_RETRY_DELAYS,
    sleep_fn: Callable[[float], Any] = time.sleep,
    stop_check: Callable[[], bool] | None = None,
) -> tuple[Any, int]:
    """PUT /helix/chat/pins を実行し、404 反映遅延時のみ短時間バックオフで再試行する。"""
    res_data: Any = {}
    code = 0
    max_attempts = 1 + len(retry_delays)
    for attempt in range(max_attempts):
        if stop_check is not None and stop_check():
            return {"error": "cancelled"}, 0
        try:
            res_data, code = pin_twitch_chat_message(
                broadcaster_id,
                moderator_id,
                message_id,
                config=config,
                twitch_req_fn=twitch_req_fn,
            )
        except Exception as exc:
            res_data, code = {"error": type(exc).__name__}, 0
        if code in (200, 204, 409):
            return res_data, code
        if code != 404 or attempt >= len(retry_delays):
            return res_data, code
        delay = retry_delays[attempt]
        if delay > 0:
            sleep_fn(delay)
    return res_data, code


class StreamPrepAutoPinWorker:
    """OBS Hub の配信開始イベントを購読し、オプトイン時に Twitch 固定コメントを自動投稿＆ピン留めするワーカー。

    import 時にスレッド起動やファイル I/O は一切行わない（T7）。
    """

    def __init__(
        self,
        *,
        stream_prep_file: str | None = None,
        config_loader: Callable[[], dict[str, Any]] | None = None,
        config_saver: Callable[[dict[str, Any]], Any] | None = None,
        twitch_req_fn: Callable[..., tuple[Any, int]] | None = None,
        broadcaster_resolver: Callable[[str, dict[str, Any]], str | None] | None = None,
        validate_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        subscribe_fn: Callable[..., int] | None = None,
        unsubscribe_fn: Callable[[int], Any] | None = None,
        sleep_fn: Callable[[float], Any] = time.sleep,
        timer_factory: Callable[..., Any] | None = None,
        pin_retry_delays: tuple[float, ...] = PIN_404_RETRY_DELAYS,
    ) -> None:
        self._stream_prep_file = stream_prep_file
        self._config_loader = config_loader
        self._config_saver = config_saver
        self._twitch_req_fn = twitch_req_fn
        self._broadcaster_resolver = broadcaster_resolver
        self._validate_fn = validate_fn
        self._subscribe_fn = subscribe_fn
        self._unsubscribe_fn = unsubscribe_fn
        self._sleep_fn = sleep_fn
        self._timer_factory = timer_factory or threading.Timer
        self._pin_retry_delays = pin_retry_delays

        self._send_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._diag_lock = threading.Lock()

        self._started = False
        self._stopping = False
        self._sub_id: int | None = None
        self._active_unsub_fn: Callable[[int], Any] | None = None
        self._session_sent = False
        self._last_message_id = ""
        self._timer: Any = None
        self._timer_gen = 0
        self._pending_delay_sec: int | None = None
        self._last_hub_epoch: int | None = None
        self._diagnostics: deque[dict[str, Any]] = deque(maxlen=MAX_DIAGNOSTICS_ENTRIES)

    # -- 診断ログ（非秘密・構造化） -------------------------------------------
    def record_diag(
        self,
        *,
        trigger: str,
        outcome: str,
        skipped_reason: str = "",
        error_category: str = "",
        http_status: int | None = None,
        drop_reason_code: str = "",
        message_id: str = "",
        delay_sec: int | None = None,
        hub_epoch: int | None = None,
        text_len: int | None = None,
    ) -> dict[str, Any]:
        """固定コメント本文・アクセストークン等の秘密情報を一切含めない診断ログを記録する。"""
        entry: dict[str, Any] = {
            "ts": _utc_now_iso(),
            "trigger": str(trigger or ""),
            "outcome": str(outcome or ""),
            "skipped_reason": str(skipped_reason or ""),
            "error_category": str(error_category or ""),
            "http_status": int(http_status) if isinstance(http_status, int) and not isinstance(http_status, bool) else None,
            "drop_reason_code": str(drop_reason_code or "")[:64],
            "message_id": str(message_id or "")[:128],
            "delay_sec": int(delay_sec) if isinstance(delay_sec, int) and not isinstance(delay_sec, bool) else None,
            "hub_epoch": int(hub_epoch) if isinstance(hub_epoch, int) and not isinstance(hub_epoch, bool) else None,
            "text_len": int(text_len) if isinstance(text_len, int) and not isinstance(text_len, bool) else None,
        }
        with self._diag_lock:
            self._diagnostics.append(entry)
        return entry

    def get_diagnostics(self) -> dict[str, Any]:
        with self._state_lock:
            runtime = {
                "session_sent": bool(self._session_sent),
                "pending_timer": self._timer is not None,
                "pending_delay_sec": self._pending_delay_sec,
                "last_message_id": self._last_message_id,
                "worker_started": bool(self._started),
            }
        with self._diag_lock:
            entries = list(self._diagnostics)
        return {
            "status": "ok",
            "runtime": runtime,
            "entries": entries,
        }

    def reset_for_tests(self) -> None:
        self.stop()
        with self._state_lock:
            self._stopping = False
            self._session_sent = False
            self._last_message_id = ""
            self._timer = None
            self._timer_gen = 0
            self._pending_delay_sec = None
            self._last_hub_epoch = None
        with self._diag_lock:
            self._diagnostics.clear()

    # -- ライフサイクル（T4 / 監査観点 2: 対称な開始・停止） ------------------
    def start(self) -> bool:
        with self._state_lock:
            if self._started:
                return True
            self._stopping = False

        sub_fn = self._subscribe_fn
        unsub_fn = self._unsubscribe_fn
        if sub_fn is None:
            try:
                from .obs_hub import subscribe_obs_hub, unsubscribe_obs_hub
                sub_fn = subscribe_obs_hub
                unsub_fn = unsubscribe_obs_hub
            except Exception as exc:
                print(
                    f"[stream_prep] 警告: obs_hub の読み込みに失敗したため自動固定コメントを無効化します: {exc}",
                    file=sys.stderr,
                )
                return False

        try:
            sub_id = sub_fn(
                self._on_obs_event,
                event_types=("stream_state_changed", "connection_state"),
            )
        except Exception as exc:
            print(
                f"[stream_prep] 警告: OBS Hub 購読登録に失敗しました: {exc}",
                file=sys.stderr,
            )
            return False

        with self._state_lock:
            if self._stopping:
                should_unsub = True
            else:
                self._sub_id = sub_id
                self._active_unsub_fn = unsub_fn
                self._started = True
                should_unsub = False

        if should_unsub and callable(unsub_fn):
            try:
                unsub_fn(sub_id)
            except Exception:
                pass
            return False
        return True

    def stop(self) -> None:
        with self._state_lock:
            self._stopping = True
            self._timer_gen += 1
            timer = self._timer
            self._timer = None
            self._pending_delay_sec = None
            sub_id = self._sub_id
            self._sub_id = None
            unsub_fn = self._active_unsub_fn
            self._active_unsub_fn = None
            self._started = False

        if timer is not None:
            try:
                timer.cancel()
            except Exception:
                pass
        if sub_id is not None and callable(unsub_fn):
            try:
                unsub_fn(sub_id)
            except Exception:
                pass

    # -- 状態操作ヘルパー -----------------------------------------------------
    def _cancel_timer_locked(self) -> tuple[Any, bool]:
        self._timer_gen += 1
        timer = self._timer
        had_timer = timer is not None
        self._timer = None
        self._pending_delay_sec = None
        return timer, had_timer

    def cancel_pending_timer(self, *, reason: str = "", hub_epoch: int | None = None) -> bool:
        with self._state_lock:
            timer, had_timer = self._cancel_timer_locked()
        if timer is not None:
            try:
                timer.cancel()
            except Exception:
                pass
        if had_timer and reason:
            self.record_diag(
                trigger="obs_event",
                outcome="skipped",
                skipped_reason=reason,
                hub_epoch=hub_epoch,
            )
        return had_timer

    def mark_session_sent(self, message_id: str = "") -> None:
        with self._state_lock:
            self._session_sent = True
            if message_id:
                self._last_message_id = str(message_id)
            timer, _ = self._cancel_timer_locked()
        if timer is not None:
            try:
                timer.cancel()
            except Exception:
                pass

    def record_last_message_id(self, message_id: str) -> None:
        if not message_id:
            return
        with self._state_lock:
            self._last_message_id = str(message_id)

    def on_config_updated(self, saved_config: dict[str, Any]) -> None:
        pc = saved_config.get("pinned_comment") if isinstance(saved_config, dict) else None
        if not isinstance(pc, dict):
            return
        if not pc.get("enabled") or not pc.get("auto_pin_on_stream_start"):
            self.cancel_pending_timer(reason="config_disabled")

    # -- OBS Hub イベントコールバック（T1/T4/T5/T9） --------------------------
    def _on_obs_event(self, event_name: str, payload: Any) -> None:
        try:
            self._handle_obs_event(event_name, payload)
        except Exception as exc:
            print(f"[stream_prep] OBS イベント処理で例外が発生しました: {exc}", file=sys.stderr)
            self.record_diag(
                trigger="obs_event",
                outcome="error",
                error_category="internal_error",
            )

    def _handle_obs_event(self, event_name: str, payload: Any) -> None:
        data = payload if isinstance(payload, dict) else {}
        raw_epoch = data.get("epoch")
        hub_epoch = raw_epoch if isinstance(raw_epoch, int) and not isinstance(raw_epoch, bool) else None

        if event_name == "connection_state":
            conn_state = str(data.get("state") or "")
            timer_to_cancel = None
            had_timer = False
            with self._state_lock:
                epoch_changed = (
                    hub_epoch is not None
                    and self._last_hub_epoch is not None
                    and hub_epoch != self._last_hub_epoch
                )
                if conn_state != "connected" or epoch_changed:
                    timer_to_cancel, had_timer = self._cancel_timer_locked()
                if hub_epoch is not None:
                    self._last_hub_epoch = hub_epoch
            if timer_to_cancel is not None:
                try:
                    timer_to_cancel.cancel()
                except Exception:
                    pass
            if had_timer:
                self.record_diag(
                    trigger="obs_event",
                    outcome="skipped",
                    skipped_reason="obs_connection_changed",
                    hub_epoch=hub_epoch,
                )
            return

        if event_name != "stream_state_changed":
            return

        out_state = data.get("state")
        if not isinstance(out_state, str):
            return

        # epoch 変化時は古い予約を破棄（T5）
        old_timer = None
        with self._state_lock:
            if (
                hub_epoch is not None
                and self._last_hub_epoch is not None
                and hub_epoch != self._last_hub_epoch
            ):
                old_timer, _ = self._cancel_timer_locked()
            if hub_epoch is not None:
                self._last_hub_epoch = hub_epoch
        if old_timer is not None:
            try:
                old_timer.cancel()
            except Exception:
                pass

        # 配信停止の厳密一致でのみセッション内送信済みフラグをリセット
        if out_state == "OBS_WEBSOCKET_OUTPUT_STOPPED":
            timer_to_cancel = None
            with self._state_lock:
                self._session_sent = False
                timer_to_cancel, _ = self._cancel_timer_locked()
            if timer_to_cancel is not None:
                try:
                    timer_to_cancel.cancel()
                except Exception:
                    pass
            self.record_diag(
                trigger="obs_event",
                outcome="ok",
                skipped_reason="session_reset",
                hub_epoch=hub_epoch,
            )
            return

        # 配信開始の厳密一致のみ発火対象（STARTING / RECONNECTING 等では発火しない: T9）
        if out_state != "OBS_WEBSOCKET_OUTPUT_STARTED":
            return

        with self._state_lock:
            if self._stopping:
                return
            already_sent = self._session_sent

        prep_cfg, _, _ = load_stream_prep_config(self._stream_prep_file)
        pc = prep_cfg.get("pinned_comment") if isinstance(prep_cfg, dict) else None
        if not isinstance(pc, dict):
            pc = _default_pinned_comment()

        if not pc.get("auto_pin_on_stream_start"):
            self.record_diag(
                trigger="auto_obs_start",
                outcome="skipped",
                skipped_reason="auto_pin_disabled",
                hub_epoch=hub_epoch,
            )
            return

        if not pc.get("enabled"):
            self.record_diag(
                trigger="auto_obs_start",
                outcome="skipped",
                skipped_reason="disabled_for_stream",
                hub_epoch=hub_epoch,
            )
            return

        text = str(pc.get("text") or "").strip()
        if not text:
            self.record_diag(
                trigger="auto_obs_start",
                outcome="skipped",
                skipped_reason="empty_text",
                hub_epoch=hub_epoch,
                text_len=0,
            )
            return

        if already_sent:
            self.record_diag(
                trigger="auto_obs_start",
                outcome="skipped",
                skipped_reason="session_already_sent",
                hub_epoch=hub_epoch,
                text_len=len(text),
            )
            return

        raw_delay = pc.get("auto_pin_delay_sec", AUTO_PIN_DELAY_DEFAULT)
        if isinstance(raw_delay, bool) or not isinstance(raw_delay, int):
            delay_sec = AUTO_PIN_DELAY_DEFAULT
        else:
            delay_sec = max(AUTO_PIN_DELAY_MIN, min(AUTO_PIN_DELAY_MAX, raw_delay))

        prev_timer = None
        new_timer = None
        with self._state_lock:
            if self._stopping or self._session_sent:
                return
            prev_timer, _ = self._cancel_timer_locked()
            my_gen = self._timer_gen
            self._pending_delay_sec = delay_sec
            new_timer = self._timer_factory(
                delay_sec,
                self._run_scheduled_auto_pin,
                args=(my_gen, hub_epoch, delay_sec),
            )
            if hasattr(new_timer, "daemon"):
                try:
                    new_timer.daemon = True
                except Exception:
                    pass
            self._timer = new_timer

        if prev_timer is not None:
            try:
                prev_timer.cancel()
            except Exception:
                pass
        if new_timer is not None:
            new_timer.start()

    def _run_scheduled_auto_pin(self, my_gen: int, hub_epoch: int | None, delay_sec: int) -> None:
        try:
            with self._send_lock:
                self._execute_scheduled_auto_pin_locked(my_gen, hub_epoch, delay_sec)
        except Exception as exc:
            print(f"[stream_prep] 自動固定コメント送信中に例外が発生しました: {exc}", file=sys.stderr)
            self.record_diag(
                trigger="auto_obs_start",
                outcome="error",
                error_category="internal_error",
                delay_sec=delay_sec,
                hub_epoch=hub_epoch,
            )

    def _is_generation_stale(self, my_gen: int) -> bool:
        with self._state_lock:
            return self._stopping or self._timer_gen != my_gen

    def _execute_scheduled_auto_pin_locked(
        self,
        my_gen: int,
        hub_epoch: int | None,
        delay_sec: int,
    ) -> None:
        with self._state_lock:
            if self._stopping or self._timer_gen != my_gen:
                return
            self._timer = None
            self._pending_delay_sec = None
            if self._session_sent:
                already_sent = True
            else:
                already_sent = False

        if already_sent:
            self.record_diag(
                trigger="auto_obs_start",
                outcome="skipped",
                skipped_reason="session_already_sent",
                delay_sec=delay_sec,
                hub_epoch=hub_epoch,
            )
            return

        # 実行直前に最新設定を再確認（予約後の設定変更を反映: T1）
        prep_cfg, _, _ = load_stream_prep_config(self._stream_prep_file)
        pc = prep_cfg.get("pinned_comment") if isinstance(prep_cfg, dict) else None
        if not isinstance(pc, dict):
            pc = _default_pinned_comment()

        if not pc.get("auto_pin_on_stream_start"):
            self.record_diag(
                trigger="auto_obs_start",
                outcome="skipped",
                skipped_reason="auto_pin_disabled",
                delay_sec=delay_sec,
                hub_epoch=hub_epoch,
            )
            return

        if not pc.get("enabled"):
            self.record_diag(
                trigger="auto_obs_start",
                outcome="skipped",
                skipped_reason="disabled_for_stream",
                delay_sec=delay_sec,
                hub_epoch=hub_epoch,
            )
            return

        try:
            text = _check_pinned_text(
                pc.get("text", ""),
                "pinned_comment.text",
                max_len=PINNED_COMMENT_MAX_LEN,
                allow_empty=False,
            )
        except StreamPrepValidationError:
            self.record_diag(
                trigger="auto_obs_start",
                outcome="skipped",
                skipped_reason="empty_text",
                delay_sec=delay_sec,
                hub_epoch=hub_epoch,
                text_len=0,
            )
            return

        load_cfg = self._config_loader or load_twitch_config
        save_cfg = self._config_saver or save_twitch_config
        tw_req = self._twitch_req_fn or twitch_request
        tw_resolve_bid = self._broadcaster_resolver or get_broadcaster_id_by_login
        val_fn = self._validate_fn

        cfg = load_cfg()
        if not isinstance(cfg, dict) or not (cfg.get("client_id") and cfg.get("access_token")):
            self.record_diag(
                trigger="auto_obs_start",
                outcome="skipped",
                skipped_reason="not_linked",
                delay_sec=delay_sec,
                hub_epoch=hub_epoch,
                text_len=len(text),
            )
            return

        b_id, actor_id = _resolve_twitch_actor_ids(
            cfg,
            config_saver=save_cfg,
            broadcaster_resolver=tw_resolve_bid,
            validate_fn=val_fn or validate_twitch_token,
        )
        if not b_id:
            self.record_diag(
                trigger="auto_obs_start",
                outcome="error",
                error_category="auth_error",
                delay_sec=delay_sec,
                hub_epoch=hub_epoch,
                text_len=len(text),
            )
            return

        # 重複送信防止（サーバー再起動跨ぎ）: GET /helix/chat/pins で実ピン照合
        try:
            pin_data, pin_code = get_twitch_pinned_message(
                b_id,
                actor_id,
                config=cfg,
                twitch_req_fn=tw_req,
            )
        except Exception as exc:
            pin_data, pin_code = {"error": type(exc).__name__}, 0

        if pin_code == 200 and isinstance(pin_data, dict) and isinstance(pin_data.get("data"), list):
            for item in pin_data["data"]:
                if not isinstance(item, dict):
                    continue
                msg_obj = item.get("message")
                pinned_text = ""
                if isinstance(msg_obj, dict) and isinstance(msg_obj.get("text"), str):
                    pinned_text = msg_obj["text"].strip()
                if pinned_text and pinned_text == text:
                    existing_id = str(item.get("message_id") or "")
                    self.mark_session_sent(existing_id)
                    self.record_diag(
                        trigger="auto_obs_start",
                        outcome="skipped",
                        skipped_reason="already_pinned",
                        http_status=200,
                        message_id=existing_id,
                        delay_sec=delay_sec,
                        hub_epoch=hub_epoch,
                        text_len=len(text),
                    )
                    return
        else:
            err = _classify_twitch_pinned_error(int(pin_code or 0), pin_data, phase="get_pins")
            self.record_diag(
                trigger="auto_obs_start",
                outcome="error",
                error_category=err["error_category"],
                http_status=int(pin_code or 0) or None,
                delay_sec=delay_sec,
                hub_epoch=hub_epoch,
                text_len=len(text),
            )
            if err["error_category"] in ("insufficient_scope", "auth_error", "forbidden"):
                return

        if self._is_generation_stale(my_gen):
            return

        _execute_send_and_pin_core(
            text=text,
            cfg=cfg,
            b_id=b_id,
            actor_id=actor_id,
            trigger="auto_obs_start",
            worker=self,
            config_loader=load_cfg,
            twitch_req_fn=tw_req,
            validate_fn=val_fn,
            retry_delays=self._pin_retry_delays,
            sleep_fn=self._sleep_fn,
            stop_check=lambda: self._is_generation_stale(my_gen),
            delay_sec=delay_sec,
            hub_epoch=hub_epoch,
        )


_AUTO_PIN_WORKER = StreamPrepAutoPinWorker()


def _execute_send_and_pin_core(
    *,
    text: str,
    cfg: dict[str, Any],
    b_id: str,
    actor_id: str,
    trigger: str,
    worker: StreamPrepAutoPinWorker,
    config_loader: Callable[[], dict[str, Any]],
    twitch_req_fn: Callable[..., tuple[Any, int]],
    validate_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    retry_delays: tuple[float, ...] = PIN_404_RETRY_DELAYS,
    sleep_fn: Callable[[float], Any] = time.sleep,
    stop_check: Callable[[], bool] | None = None,
    delay_sec: int | None = None,
    hub_epoch: int | None = None,
) -> dict[str, Any]:
    """2 段階固定コメント送信（POST /helix/chat/messages → is_sent 検証 → PUT /helix/chat/pins）。

    呼び出し元が worker._send_lock を保持していること。
    """
    try:
        send_data, send_code = send_twitch_chat_message(
            b_id,
            actor_id,
            text,
            config=cfg,
            twitch_req_fn=twitch_req_fn,
        )
    except Exception as exc:
        send_data, send_code = {"error": type(exc).__name__}, 0

    if send_code != 200:
        missing_opt: list[str] | None = None
        if send_code == 401 and validate_fn is not None:
            try:
                t_info = validate_fn(cfg)
                if isinstance(t_info, dict) and t_info.get("valid"):
                    mo = t_info.get("missing_optional_scopes")
                    if isinstance(mo, list) and mo:
                        missing_opt = list(mo)
            except Exception:
                pass
        err = _classify_twitch_pinned_error(
            int(send_code or 0),
            send_data,
            phase="send",
            missing_optional_scopes=missing_opt,
        )
        worker.record_diag(
            trigger=trigger,
            outcome="error",
            error_category=err["error_category"],
            http_status=int(send_code or 0) or None,
            delay_sec=delay_sec,
            hub_epoch=hub_epoch,
            text_len=len(text),
        )
        return {
            "status": "error",
            "mode": "send_and_pin",
            "sent": False,
            "pinned": False,
            "http_status": int(send_code or 0) or None,
            **err,
        }

    # HTTP 200 であっても data[0].is_sent を必ず検証する
    items = send_data.get("data") if isinstance(send_data, dict) else None
    first = items[0] if isinstance(items, list) and len(items) > 0 and isinstance(items[0], dict) else None
    if first is None:
        worker.record_diag(
            trigger=trigger,
            outcome="error",
            error_category="api_error",
            http_status=200,
            delay_sec=delay_sec,
            hub_epoch=hub_epoch,
            text_len=len(text),
        )
        return {
            "status": "error",
            "mode": "send_and_pin",
            "sent": False,
            "pinned": False,
            "error_category": "api_error",
            "error_label": "APIエラー",
            "transient": True,
            "needs_reauth": False,
            "http_status": 200,
            "message": "Twitch チャット投稿の応答形式が不正でした。",
        }

    is_sent = first.get("is_sent") is True
    message_id = str(first.get("message_id") or "").strip()
    if not is_sent:
        drop_reason = first.get("drop_reason") if isinstance(first.get("drop_reason"), dict) else {}
        drop_code = str(drop_reason.get("code") or "").strip()
        drop_msg = str(drop_reason.get("message") or "").strip()
        if trigger == "auto_obs_start" and drop_code == "msg_duplicate":
            worker.mark_session_sent(message_id)
            worker.record_diag(
                trigger=trigger,
                outcome="skipped",
                skipped_reason="msg_duplicate",
                http_status=200,
                drop_reason_code=drop_code,
                message_id=message_id,
                delay_sec=delay_sec,
                hub_epoch=hub_epoch,
                text_len=len(text),
            )
            return {
                "status": "skipped",
                "mode": "send_and_pin",
                "sent": False,
                "pinned": False,
                "skipped_reason": "msg_duplicate",
                "drop_reason_code": drop_code,
                "message": "直前と同一のメッセージのため自動送信をスキップしました。",
            }
        transient_drop = drop_code in ("slow_mode", "msg_ratelimit")
        worker.record_diag(
            trigger=trigger,
            outcome="error",
            error_category="message_dropped",
            http_status=200,
            drop_reason_code=drop_code,
            message_id=message_id,
            delay_sec=delay_sec,
            hub_epoch=hub_epoch,
            text_len=len(text),
        )
        detail = f" ({drop_code})" if drop_code else ""
        msg_text = f"Twitch チャット投稿が受理されませんでした{detail}。"
        if drop_msg:
            msg_text = f"{msg_text} {drop_msg}"
        return {
            "status": "error",
            "mode": "send_and_pin",
            "sent": False,
            "pinned": False,
            "error_category": "message_dropped",
            "error_label": "投稿拒否",
            "drop_reason_code": drop_code,
            "transient": transient_drop,
            "needs_reauth": False,
            "http_status": 200,
            "message": msg_text,
        }

    if not message_id:
        worker.record_diag(
            trigger=trigger,
            outcome="error",
            error_category="api_error",
            http_status=200,
            delay_sec=delay_sec,
            hub_epoch=hub_epoch,
            text_len=len(text),
        )
        return {
            "status": "error",
            "mode": "send_and_pin",
            "sent": True,
            "pinned": False,
            "error_category": "api_error",
            "error_label": "APIエラー",
            "transient": True,
            "needs_reauth": False,
            "http_status": 200,
            "message": "チャット投稿は成功しましたが message_id を取得できませんでした。",
        }

    # Step 2: PUT /helix/chat/pins（duration_seconds 省略＝無期限ピン留め、404 のみ短時間リトライ）
    fresh_cfg = config_loader() if callable(config_loader) else cfg
    if not isinstance(fresh_cfg, dict) or not fresh_cfg.get("access_token"):
        fresh_cfg = cfg
    pin_data, pin_code = _pin_message_with_retry(
        b_id,
        actor_id,
        message_id,
        config=fresh_cfg,
        twitch_req_fn=twitch_req_fn,
        retry_delays=retry_delays,
        sleep_fn=sleep_fn,
        stop_check=stop_check,
    )

    if pin_code in (200, 204, 409):
        worker.mark_session_sent(message_id)
        worker.record_diag(
            trigger=trigger,
            outcome="ok",
            http_status=int(pin_code),
            message_id=message_id,
            delay_sec=delay_sec,
            hub_epoch=hub_epoch,
            text_len=len(text),
        )
        already = pin_code == 409
        return {
            "status": "ok",
            "mode": "send_and_pin",
            "sent": True,
            "pinned": True,
            "already_pinned": already,
            "message_id": message_id,
            "http_status": int(pin_code),
            "message": (
                "固定コメントを投稿し、すでにピン留め済みであることを確認しました。"
                if already
                else "Twitch に固定コメントを投稿して無期限ピン留めしました。"
            ),
        }

    worker.record_last_message_id(message_id)
    missing_opt_pin: list[str] | None = None
    if pin_code == 401 and validate_fn is not None:
        try:
            t_info = validate_fn(fresh_cfg)
            if isinstance(t_info, dict) and t_info.get("valid"):
                mo = t_info.get("missing_optional_scopes")
                if isinstance(mo, list) and mo:
                    missing_opt_pin = list(mo)
        except Exception:
            pass
    err = _classify_twitch_pinned_error(
        int(pin_code or 0),
        pin_data,
        phase="pin",
        missing_optional_scopes=missing_opt_pin,
    )
    worker.record_diag(
        trigger=trigger,
        outcome="partial",
        error_category=err["error_category"],
        http_status=int(pin_code or 0) or None,
        message_id=message_id,
        delay_sec=delay_sec,
        hub_epoch=hub_epoch,
        text_len=len(text),
    )
    return {
        "status": "partial",
        "mode": "send_and_pin",
        "sent": True,
        "pinned": False,
        "message_id": message_id,
        "pin_retryable": True,
        "http_status": int(pin_code or 0) or None,
        **err,
    }


def send_pinned_comment(
    text: Any,
    *,
    config_loader: Callable[[], dict[str, Any]] | None = None,
    config_saver: Callable[[dict[str, Any]], Any] | None = None,
    twitch_req_fn: Callable[..., tuple[Any, int]] | None = None,
    broadcaster_resolver: Callable[[str, dict[str, Any]], str | None] | None = None,
    validate_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    scope_checker: Callable[[], dict[str, Any] | None] | None = None,
    retry_delays: tuple[float, ...] = PIN_404_RETRY_DELAYS,
    sleep_fn: Callable[[float], Any] = time.sleep,
    worker: StreamPrepAutoPinWorker | None = None,
) -> dict[str, Any]:
    """手動実行: Twitch チャット投稿 → 無期限ピン留めの 2 段階実行。"""
    cleaned_text = _check_pinned_text(
        text,
        "text",
        max_len=PINNED_COMMENT_MAX_LEN,
        allow_empty=False,
    )
    target_worker = worker or _AUTO_PIN_WORKER
    load_cfg = config_loader or load_twitch_config
    save_cfg = config_saver or save_twitch_config
    tw_req = twitch_req_fn or twitch_request
    tw_resolve_bid = broadcaster_resolver or get_broadcaster_id_by_login

    with target_worker._send_lock:
        cfg = load_cfg()
        if not isinstance(cfg, dict) or not (cfg.get("client_id") and cfg.get("access_token")):
            target_worker.record_diag(
                trigger="manual",
                outcome="error",
                error_category="not_linked",
                text_len=len(cleaned_text),
            )
            return {
                "status": "error",
                "mode": "send_and_pin",
                "sent": False,
                "pinned": False,
                "error_category": "not_linked",
                "error_label": "未連携",
                "transient": False,
                "needs_reauth": False,
                "message": "Twitch が未連携のため固定コメントを送信できません。",
            }

        if scope_checker is not None:
            cached_auth = scope_checker()
            if isinstance(cached_auth, dict) and cached_auth.get("token_valid"):
                missing_opt = list(cached_auth.get("missing_optional_scopes") or [])
                if missing_opt:
                    err = _classify_twitch_pinned_error(
                        401,
                        {"error": "missing scope"},
                        phase="send",
                        missing_optional_scopes=missing_opt,
                    )
                    target_worker.record_diag(
                        trigger="manual",
                        outcome="error",
                        error_category="insufficient_scope",
                        http_status=401,
                        text_len=len(cleaned_text),
                    )
                    return {
                        "status": "error",
                        "mode": "send_and_pin",
                        "sent": False,
                        "pinned": False,
                        "http_status": 401,
                        **err,
                    }

        b_id, actor_id = _resolve_twitch_actor_ids(
            cfg,
            config_saver=save_cfg,
            broadcaster_resolver=tw_resolve_bid,
            validate_fn=validate_fn or validate_twitch_token,
        )
        if not b_id:
            target_worker.record_diag(
                trigger="manual",
                outcome="error",
                error_category="auth_error",
                text_len=len(cleaned_text),
            )
            return {
                "status": "error",
                "mode": "send_and_pin",
                "sent": False,
                "pinned": False,
                "error_category": "auth_error",
                "error_label": "設定不足",
                "transient": False,
                "needs_reauth": True,
                "message": "Twitch の broadcaster_id を取得できませんでした。外部連携タブで再確認してください。",
            }

        return _execute_send_and_pin_core(
            text=cleaned_text,
            cfg=cfg,
            b_id=b_id,
            actor_id=actor_id,
            trigger="manual",
            worker=target_worker,
            config_loader=load_cfg,
            twitch_req_fn=tw_req,
            validate_fn=validate_fn,
            retry_delays=retry_delays,
            sleep_fn=sleep_fn,
        )


def pin_existing_comment(
    message_id: Any,
    *,
    config_loader: Callable[[], dict[str, Any]] | None = None,
    config_saver: Callable[[dict[str, Any]], Any] | None = None,
    twitch_req_fn: Callable[..., tuple[Any, int]] | None = None,
    broadcaster_resolver: Callable[[str, dict[str, Any]], str | None] | None = None,
    validate_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    scope_checker: Callable[[], dict[str, Any] | None] | None = None,
    worker: StreamPrepAutoPinWorker | None = None,
) -> dict[str, Any]:
    """投稿成功・ピン失敗時のピン留め単独再試行（チャット再投稿は一切行わない）。"""
    cleaned_id = _check_pinned_text(
        message_id,
        "message_id",
        max_len=128,
        allow_empty=False,
    )
    target_worker = worker or _AUTO_PIN_WORKER
    load_cfg = config_loader or load_twitch_config
    save_cfg = config_saver or save_twitch_config
    tw_req = twitch_req_fn or twitch_request
    tw_resolve_bid = broadcaster_resolver or get_broadcaster_id_by_login

    with target_worker._send_lock:
        cfg = load_cfg()
        if not isinstance(cfg, dict) or not (cfg.get("client_id") and cfg.get("access_token")):
            target_worker.record_diag(
                trigger="pin_retry",
                outcome="error",
                error_category="not_linked",
                message_id=cleaned_id,
            )
            return {
                "status": "error",
                "mode": "pin_only",
                "pinned": False,
                "message_id": cleaned_id,
                "error_category": "not_linked",
                "error_label": "未連携",
                "transient": False,
                "needs_reauth": False,
                "message": "Twitch が未連携のためピン留めを再試行できません。",
            }

        if scope_checker is not None:
            cached_auth = scope_checker()
            if isinstance(cached_auth, dict) and cached_auth.get("token_valid"):
                missing_opt = list(cached_auth.get("missing_optional_scopes") or [])
                if "moderator:manage:chat_messages" in missing_opt:
                    err = _classify_twitch_pinned_error(
                        401,
                        {"error": "missing scope"},
                        phase="pin",
                        missing_optional_scopes=missing_opt,
                    )
                    target_worker.record_diag(
                        trigger="pin_retry",
                        outcome="error",
                        error_category="insufficient_scope",
                        http_status=401,
                        message_id=cleaned_id,
                    )
                    return {
                        "status": "error",
                        "mode": "pin_only",
                        "pinned": False,
                        "message_id": cleaned_id,
                        "pin_retryable": True,
                        "http_status": 401,
                        **err,
                    }

        b_id, actor_id = _resolve_twitch_actor_ids(
            cfg,
            config_saver=save_cfg,
            broadcaster_resolver=tw_resolve_bid,
            validate_fn=validate_fn or validate_twitch_token,
        )
        if not b_id:
            target_worker.record_diag(
                trigger="pin_retry",
                outcome="error",
                error_category="auth_error",
                message_id=cleaned_id,
            )
            return {
                "status": "error",
                "mode": "pin_only",
                "pinned": False,
                "message_id": cleaned_id,
                "error_category": "auth_error",
                "error_label": "設定不足",
                "transient": False,
                "needs_reauth": True,
                "message": "Twitch の broadcaster_id を取得できませんでした。",
            }

        pin_data, pin_code = _pin_message_with_retry(
            b_id,
            actor_id,
            cleaned_id,
            config=cfg,
            twitch_req_fn=tw_req,
            retry_delays=(),
        )
        if pin_code in (200, 204, 409):
            target_worker.mark_session_sent(cleaned_id)
            target_worker.record_diag(
                trigger="pin_retry",
                outcome="ok",
                http_status=int(pin_code),
                message_id=cleaned_id,
            )
            already = pin_code == 409
            return {
                "status": "ok",
                "mode": "pin_only",
                "pinned": True,
                "already_pinned": already,
                "message_id": cleaned_id,
                "http_status": int(pin_code),
                "message": (
                    "すでにピン留め済みであることを確認しました。"
                    if already
                    else "既存メッセージの無期限ピン留めが完了しました。"
                ),
            }

        missing_opt_pin: list[str] | None = None
        if pin_code == 401 and validate_fn is not None:
            try:
                t_info = validate_fn(cfg)
                if isinstance(t_info, dict) and t_info.get("valid"):
                    mo = t_info.get("missing_optional_scopes")
                    if isinstance(mo, list) and mo:
                        missing_opt_pin = list(mo)
            except Exception:
                pass
        err = _classify_twitch_pinned_error(
            int(pin_code or 0),
            pin_data,
            phase="pin",
            missing_optional_scopes=missing_opt_pin,
        )
        target_worker.record_diag(
            trigger="pin_retry",
            outcome="error",
            error_category=err["error_category"],
            http_status=int(pin_code or 0) or None,
            message_id=cleaned_id,
        )
        return {
            "status": "error",
            "mode": "pin_only",
            "pinned": False,
            "message_id": cleaned_id,
            "pin_retryable": True,
            "http_status": int(pin_code or 0) or None,
            **err,
        }


def execute_pinned_comment_action(
    req_data: dict[str, Any],
    *,
    config_loader: Callable[[], dict[str, Any]] | None = None,
    config_saver: Callable[[dict[str, Any]], Any] | None = None,
    twitch_req_fn: Callable[..., tuple[Any, int]] | None = None,
    broadcaster_resolver: Callable[[str, dict[str, Any]], str | None] | None = None,
    validate_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    scope_checker: Callable[[], dict[str, Any] | None] | None = None,
    worker: StreamPrepAutoPinWorker | None = None,
) -> dict[str, Any]:
    """POST /api/stream-prep/pinned-comment/send のディスパッチャ。"""
    if not isinstance(req_data, dict):
        raise StreamPrepValidationError("リクエストボディは JSON オブジェクトで指定してください。")
    raw_mode = req_data.get("mode", "send_and_pin")
    if not isinstance(raw_mode, str):
        raise StreamPrepValidationError("mode は文字列で指定してください。")
    mode = raw_mode.strip()
    if mode == "send_and_pin":
        return send_pinned_comment(
            req_data.get("text"),
            config_loader=config_loader,
            config_saver=config_saver,
            twitch_req_fn=twitch_req_fn,
            broadcaster_resolver=broadcaster_resolver,
            validate_fn=validate_fn,
            scope_checker=scope_checker,
            worker=worker,
        )
    if mode == "pin_only":
        return pin_existing_comment(
            req_data.get("message_id"),
            config_loader=config_loader,
            config_saver=config_saver,
            twitch_req_fn=twitch_req_fn,
            broadcaster_resolver=broadcaster_resolver,
            validate_fn=validate_fn,
            scope_checker=scope_checker,
            worker=worker,
        )
    raise StreamPrepValidationError("mode は send_and_pin または pin_only を指定してください。")


def start_stream_prep_auto_pin() -> bool:
    """常駐ワーカー（OBS Hub 配信開始連動自動固定コメント）を開始する。"""
    return _AUTO_PIN_WORKER.start()


def stop_stream_prep_auto_pin() -> None:
    """常駐ワーカーを停止し、OBS Hub 購読解除・保留タイマー破棄を行う。"""
    _AUTO_PIN_WORKER.stop()


def get_stream_prep_diagnostics() -> dict[str, Any]:
    """非秘密の診断ログ（直近 50 件）と現在のランタイム状態を返す。"""
    return _AUTO_PIN_WORKER.get_diagnostics()

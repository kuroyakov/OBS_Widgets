"""配信準備補助ボード (Issue #191 Phase 1) バックエンドモジュール。

- data/stream_prep.json への原子保存（RLock + 0o600 + fsync + os.replace）と破損退避（ST-2/ST-4）
- 3 プラットフォーム（Twitch / YouTube Live / ツイキャスライブ）の連携状態集約（外部 API 未呼出）
- 「タイトル＋カテゴリ」ストック・プラットフォーム別テンプレート・カテゴリ履歴の検証と永続化
- 4 種プレースホルダー（{title}, {category}, {end_time}, {date}）の 1 パス単純置換と制約検証
- 一括適用オーケストレーション（Twitch 既存 API / YouTube 既存枠作成 / ツイキャス コピー支援、部分失敗許容）
"""
from __future__ import annotations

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

from .config import DATA_DIR, load_twitch_config, save_twitch_config
from .twitch_api import get_broadcaster_id_by_login, twitch_request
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
MAX_RECENT_CATEGORIES = 20
MAX_LABEL_LEN = 80
MAX_BASE_TITLE_LEN = 200
MAX_CATEGORY_LABEL_LEN = 80
MAX_GAME_NAME_LEN = 120
MAX_TEMPLATE_LEN = 300
TWITCH_TITLE_MAX_LEN = 140
YOUTUBE_TITLE_MAX_LEN = 100

DEFAULT_TEMPLATES = {
    "twitch": "{title}",
    "youtube": "{title}",
    "twitcasting": "{title}",
}

_LOCK = threading.RLock()


class StreamPrepValidationError(ValueError):
    """配信準備ボード設定・入力の検証エラー。"""


def _default_config() -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "presets": [],
        "templates": dict(DEFAULT_TEMPLATES),
        "recent_categories": [],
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
    """複数設定キー（presets / templates / recent_categories）を単一ロック内で原子検証・保存する（ST-4）。"""
    if not isinstance(updates, dict):
        raise StreamPrepValidationError("リクエストボディは JSON オブジェクトで指定してください。")
    allowed_keys = frozenset({"presets", "templates", "recent_categories"})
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
        current["schema_version"] = SCHEMA_VERSION
        _save_unlocked(target, current)
        return copy.deepcopy(current)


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
                "api_pin": False,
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

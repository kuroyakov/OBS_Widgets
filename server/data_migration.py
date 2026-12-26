"""外部化 data/ への旧データ候補検出・読み取り専用プレビュー・承認制原子コピー移行 (Issue #231 Phase 1)。

設計不変条件:
- 無言自動取り込み禁止: サーバー起動時や候補一覧取得時には一切コピー・変更を行わない。
- 秘密値非露出: 候補一覧・プレビュー・移行結果のいずれにもトークン・パスワード・秘密鍵等の値を含めない。
- 移行元保全: 移行元フォルダ・ファイルは削除もリネームもせず保持し、完了後に `.migrated_to_external` のみ記録する。
- 上書き防止: 移行先 `DATA_DIR` に既にユーザー設定・保存データが存在する場合は 409 で拒否する
  （ただし `GET /api/auth/token` が初回自動生成したのみの未設定 `twitch_config.json` と稼働ログ `logs/` のみの状態は未設定として扱う）。
- 単一ロック原子移行 (ST-4): 事前ステージング検証と移行元マーカー一時ファイル作成が両方成功してから配置し、
  途中失敗時は半端な状態を残さない。また稼働中 `logs/server.log` 等と衝突するログは `.imported` 別名で保存してロック競合を回避する。
"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
import json
import os
import re
import shutil
import stat
import tempfile
import threading
from typing import Any

from . import config as server_config

EXTERNAL_MIGRATION_MARKER = ".migrated_to_external"

_DATA_MIGRATION_LOCK = threading.RLock()

_KNOWN_ROOT_USER_FILES = (
    "twitch_config.json",
    "pngtuber_config.json",
    "stream_prep.json",
    "youtube_api_client_secret.json",
    "youtube_api_state.json",
    "voice_command_config.json",
    "comment_viewer_users.json",
    "away_mic_mute_state.json",
    "subtitle_mute_link_state.json",
)
_KNOWN_USER_SUBDIRS = (
    "pngtuber_images",
    "certs",
)
_SENSITIVE_CONFIG_KEYS = (
    "client_secret",
    "access_token",
    "refresh_token",
    "obs_password",
    "twitcasting_client_secret",
    "twitcasting_access_token",
    "api_token",
)
_SENSITIVE_FILE_EXTENSIONS = (".json", ".pem", ".key")
_SIBLING_DIR_PREFIXES = ("obs-widgets", "obs_widgets")
_PATH_SPLIT_RE = re.compile(r"[/\\]+")


class DataMigrationError(ValueError):
    """データ移行の入力検証・前提エラー基底クラス。"""

    status_code = 400
    code = "invalid_source"


class DataMigrationNotFoundError(DataMigrationError):
    """指定された移行元フォルダが存在しないエラー。"""

    status_code = 404
    code = "source_not_found"


class DataMigrationConflictError(DataMigrationError):
    """移行先に既にユーザー設定が存在する場合の上書き拒否エラー (409)。"""

    status_code = 409
    code = "target_already_configured"


class DataMigrationCorruptSourceError(DataMigrationError):
    """移行元の主要設定ファイルが破損している場合の拒否エラー (422)。"""

    status_code = 422
    code = "source_config_corrupt"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ts_to_utc_iso(ts: float) -> str:
    try:
        return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OSError, OverflowError, ValueError):
        return ""


def _has_control_chars(text: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text)


def _is_temp_or_corrupt_name(name: str) -> bool:
    lower = name.lower()
    if lower.startswith("."):
        return True
    if ".tmp." in lower or lower.endswith(".tmp") or ".corrupt" in lower:
        return True
    if ".migrate.tmp." in lower:
        return True
    return False


def _is_placeholder_value(val: object) -> bool:
    if not isinstance(val, str):
        return False
    s = val.strip()
    return not s or s.upper().startswith("YOUR_")


def _build_bootstrap_default_config() -> dict[str, Any]:
    """`get_or_create_api_token()` のみが初回生成した未設定 `twitch_config.json` の既定辞書。"""
    return {
        "client_id": "",
        "client_secret": "",
        "access_token": "",
        "obs_password": "",
        "obs_ws_port": server_config.OBS_WS_UPSTREAM_PORT,
        "obs_scene_names": {},
        "obs_media_sources": {},
        "obs_filter_names": {},
        "obs_audio_sources": {},
        "streamer_name": "",
        "current_ticker": "",
        "ticker_speed": 80,
        "keyboard_bgm_fade_out_ms": server_config.DEFAULT_KEYBOARD_BGM_FADE_MS,
        "keyboard_bgm_fade_in_ms": server_config.DEFAULT_KEYBOARD_BGM_FADE_MS,
        "refresh_token": "",
        "broadcaster_id": "",
        "channel_name": "",
        "youtube_handle": "",
        "youtube_video_id": "",
        "twitcasting_client_id": "",
        "twitcasting_client_secret": "",
        "twitcasting_access_token": "",
        "twitcasting_token_expires_at": 0,
        "twitcasting_user_id": "",
        "pngtuber_source_name": "",
        "wizard_completed": False,
        "widget_styles": copy.deepcopy(server_config.DEFAULT_WIDGET_STYLES),
        "viewer_settings": dict(server_config.DEFAULT_COMMENT_VIEWER_SETTINGS),
    }


def _is_auto_bootstrapped_only_twitch_config(cfg_path: str) -> bool:
    """`twitch_config.json` が `api_token` 自動発行のみの未設定状態なら True、設定変更・破損があれば False。"""
    if os.path.islink(cfg_path) or not os.path.isfile(cfg_path):
        return False
    try:
        with open(cfg_path, "r", encoding="utf-8") as fh:
            raw_cfg = json.load(fh)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    if not isinstance(raw_cfg, dict):
        return False

    defaults = _build_bootstrap_default_config()
    for key, val in raw_cfg.items():
        if key == "api_token":
            if not isinstance(val, str):
                return False
            continue
        if key not in defaults:
            return False
        if val != defaults[key]:
            return False
    return True


def _dir_has_any_non_empty_entry(dir_path: str) -> bool:
    if os.path.islink(dir_path):
        return True
    if not os.path.isdir(dir_path):
        return False
    for cur_root, dirnames, filenames in os.walk(dir_path, followlinks=False):
        if filenames:
            return True
        for dname in dirnames:
            if os.path.islink(os.path.join(cur_root, dname)):
                return True
    return False


def target_has_existing_user_data(target_data_dir: str | os.PathLike[str] | None = None) -> bool:
    """移行先 `DATA_DIR` に既にユーザー設定・保存データ（または破損ファイル）が存在するか判定する。"""
    target = server_config.DATA_DIR if target_data_dir is None else os.fspath(target_data_dir)
    if not os.path.lexists(target):
        return False
    if os.path.islink(target) or not os.path.isdir(target):
        return True

    for fname in _KNOWN_ROOT_USER_FILES:
        if fname == "twitch_config.json":
            continue
        if os.path.lexists(os.path.join(target, fname)):
            return True

    for subdir in _KNOWN_USER_SUBDIRS:
        if _dir_has_any_non_empty_entry(os.path.join(target, subdir)):
            return True

    try:
        entries = list(os.scandir(target))
    except OSError:
        return True

    for entry in entries:
        name = entry.name
        if name == "logs":
            if entry.is_symlink():
                return True
            continue
        if name == "twitch_config.json":
            if not _is_auto_bootstrapped_only_twitch_config(entry.path):
                return True
            continue
        if entry.is_dir(follow_symlinks=False) and not _dir_has_any_non_empty_entry(entry.path):
            continue
        return True

    return False


def _paths_overlap(path_a: str, path_b: str) -> bool:
    try:
        real_a = os.path.normcase(os.path.realpath(path_a))
        real_b = os.path.normcase(os.path.realpath(path_b))
        common = os.path.commonpath([real_a, real_b])
        return common == real_a or common == real_b
    except (OSError, ValueError):
        return False


def _contains_any_symlink(dir_path: str) -> bool:
    if os.path.islink(dir_path):
        return True
    for cur_root, dirnames, filenames in os.walk(dir_path, followlinks=False):
        for dname in dirnames:
            if os.path.islink(os.path.join(cur_root, dname)):
                return True
        for fname in filenames:
            if os.path.islink(os.path.join(cur_root, fname)):
                return True
    return False


def _count_regular_files_in_dir(dir_path: str) -> tuple[int, float]:
    """ディレクトリ内の通常ファイル数（一時/隠し除外）と最新 mtime を返す。"""
    if os.path.islink(dir_path) or not os.path.isdir(dir_path):
        return 0, 0.0
    count = 0
    latest_mtime = 0.0
    for cur_root, dirnames, filenames in os.walk(dir_path, followlinks=False):
        dirnames[:] = [
            d
            for d in dirnames
            if not d.startswith(".") and not os.path.islink(os.path.join(cur_root, d))
        ]
        for fname in filenames:
            if _is_temp_or_corrupt_name(fname):
                continue
            fpath = os.path.join(cur_root, fname)
            if os.path.islink(fpath):
                continue
            try:
                st = os.stat(fpath)
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            count += 1
            if st.st_mtime > latest_mtime:
                latest_mtime = st.st_mtime
    return count, latest_mtime


def _has_known_user_data_items(dir_path: str) -> bool:
    """候補フォルダに既知の OBS_Widgets 設定・ユーザーデータが 1 つ以上あるか返す。"""
    if os.path.islink(dir_path) or not os.path.isdir(dir_path):
        return False
    for fname in _KNOWN_ROOT_USER_FILES:
        fpath = os.path.join(dir_path, fname)
        if not os.path.islink(fpath) and os.path.isfile(fpath):
            return True
    for subdir in _KNOWN_USER_SUBDIRS:
        cnt, _ = _count_regular_files_in_dir(os.path.join(dir_path, subdir))
        if cnt > 0:
            return True
    return False


def _read_migration_marker_safe(marker_path: str) -> dict[str, str]:
    """`.migrated_to_external` から非秘密メタ情報 (`migrated_at` のみ) を例外安全に読む。"""
    if os.path.islink(marker_path) or not os.path.isfile(marker_path):
        return {}
    try:
        with open(marker_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    migrated_at = data.get("migrated_at")
    if isinstance(migrated_at, str) and not _has_control_chars(migrated_at):
        return {"migrated_at": migrated_at.strip()[:64]}
    return {}


def inspect_data_dir_candidate(candidate_dir: str | os.PathLike[str]) -> dict[str, Any]:
    """旧 `data/` 候補フォルダを読み取り専用で検査し、秘密値を含まないサマリー辞書を返す。"""
    norm_dir = os.path.abspath(os.fspath(candidate_dir))
    cfg_path = os.path.join(norm_dir, "twitch_config.json")
    has_twitch_config = (not os.path.islink(cfg_path)) and os.path.isfile(cfg_path)
    config_corrupt = False
    config_warning = ""
    cfg_has_creds = False
    cfg_mtime = 0.0

    if has_twitch_config:
        try:
            cfg_mtime = os.stat(cfg_path).st_mtime
        except OSError:
            cfg_mtime = 0.0
        try:
            with open(cfg_path, "r", encoding="utf-8") as fh:
                parsed_cfg = json.load(fh)
            if not isinstance(parsed_cfg, dict):
                config_corrupt = True
                config_warning = "twitch_config.json のルート要素が JSON オブジェクトではありません。"
                cfg_has_creds = True
            else:
                cfg_has_creds = any(
                    not _is_placeholder_value(parsed_cfg.get(k)) for k in _SENSITIVE_CONFIG_KEYS
                )
        except UnicodeDecodeError:
            config_corrupt = True
            config_warning = "twitch_config.json の文字コードが不正（非 UTF-8）です。"
            cfg_has_creds = True
        except json.JSONDecodeError as exc:
            config_corrupt = True
            config_warning = (
                f"twitch_config.json の JSON 構文が破損しています (line {exc.lineno}, col {exc.colno})。"
            )
            cfg_has_creds = True
        except OSError:
            config_corrupt = True
            config_warning = "twitch_config.json を読み取れませんでした。"
            cfg_has_creds = True

    def _has_file(rel_name: str) -> bool:
        p = os.path.join(norm_dir, rel_name)
        return (not os.path.islink(p)) and os.path.isfile(p)

    has_pngtuber_config = _has_file("pngtuber_config.json")
    pngtuber_image_count, _ = _count_regular_files_in_dir(os.path.join(norm_dir, "pngtuber_images"))
    has_stream_prep = _has_file("stream_prep.json")
    has_yt_secret = _has_file("youtube_api_client_secret.json")
    has_yt_state = _has_file("youtube_api_state.json")
    has_youtube_integration = has_yt_secret or has_yt_state
    has_voice_command = _has_file("voice_command_config.json")
    has_comment_viewer_users = _has_file("comment_viewer_users.json")
    has_away_state = _has_file("away_mic_mute_state.json")
    has_subtitle_mute_state = _has_file("subtitle_mute_link_state.json")
    certs_count, _ = _count_regular_files_in_dir(os.path.join(norm_dir, "certs"))
    has_tls_certs = certs_count > 0
    log_file_count, _ = _count_regular_files_in_dir(os.path.join(norm_dir, "logs"))
    total_file_count, latest_any_mtime = _count_regular_files_in_dir(norm_dir)

    if cfg_mtime > 0.0:
        effective_mtime = cfg_mtime
        updated_at_source = "twitch_config.json"
    elif latest_any_mtime > 0.0:
        effective_mtime = latest_any_mtime
        updated_at_source = "data"
    else:
        try:
            effective_mtime = os.stat(norm_dir).st_mtime
        except OSError:
            effective_mtime = 0.0
        updated_at_source = "directory"

    has_credentials = bool(cfg_has_creds or has_yt_secret or has_yt_state or has_tls_certs)

    marker_path = os.path.join(norm_dir, EXTERNAL_MIGRATION_MARKER)
    already_migrated = (not os.path.islink(marker_path)) and os.path.isfile(marker_path)
    marker_meta = _read_migration_marker_safe(marker_path) if already_migrated else {}

    return {
        "path": norm_dir,
        "updated_at": _ts_to_utc_iso(effective_mtime),
        "updated_at_ts": round(float(effective_mtime), 3),
        "updated_at_source": updated_at_source,
        "already_migrated": already_migrated,
        "migrated_at": marker_meta.get("migrated_at", ""),
        "config_corrupt": config_corrupt,
        "config_warning": config_warning,
        "has_credentials": has_credentials,
        "summary": {
            "has_twitch_config": has_twitch_config,
            "has_credentials": has_credentials,
            "has_pngtuber_config": has_pngtuber_config,
            "pngtuber_image_count": pngtuber_image_count,
            "has_stream_prep": has_stream_prep,
            "has_youtube_integration": has_youtube_integration,
            "has_tls_certs": has_tls_certs,
            "has_voice_command": has_voice_command,
            "has_comment_viewer_users": has_comment_viewer_users,
            "has_away_state": has_away_state,
            "has_subtitle_mute_state": has_subtitle_mute_state,
            "log_file_count": log_file_count,
            "total_file_count": total_file_count,
        },
    }


def validate_and_resolve_manual_source_path(
    raw_path: object,
    *,
    target_data_dir: str | os.PathLike[str] | None = None,
) -> str:
    """手動指定された旧 `data/`（または旧展開ルート）パスを厳格検証して解決済み `data/` パスを返す。"""
    if not isinstance(raw_path, str):
        raise DataMigrationError("フォルダパスは文字列で指定してください。")
    if _has_control_chars(raw_path):
        raise DataMigrationError("フォルダパスに制御文字は使用できません。")
    stripped = raw_path.strip()
    if not stripped:
        raise DataMigrationError("フォルダパスを入力してください。")
    if len(stripped) > 1024:
        raise DataMigrationError("フォルダパスが長すぎます。")

    parts = [seg for seg in _PATH_SPLIT_RE.split(stripped) if seg]
    if ".." in parts:
        raise DataMigrationError("相対参照 ('..') を含むパスは指定できません。")

    expanded = os.path.expanduser(stripped)
    if not os.path.isabs(expanded):
        raise DataMigrationError("フォルダはフルパス（絶対パス）で指定してください。")

    norm_input = os.path.normpath(expanded)
    if os.path.islink(norm_input):
        raise DataMigrationError("シンボリックリンクは指定できません。")
    if not os.path.exists(norm_input):
        raise DataMigrationNotFoundError("指定されたフォルダが見つかりません。")
    if not os.path.isdir(norm_input):
        raise DataMigrationError("指定されたパスはフォルダではありません。")

    resolved_dir = norm_input
    if not _has_known_user_data_items(resolved_dir):
        nested_data = os.path.join(norm_input, "data")
        if os.path.islink(nested_data):
            raise DataMigrationError("シンボリックリンクを含む data フォルダは指定できません。")
        if os.path.isdir(nested_data) and _has_known_user_data_items(nested_data):
            resolved_dir = nested_data
        else:
            raise DataMigrationError(
                "指定されたフォルダ内に移行可能な OBS_Widgets の設定データが見つかりません。"
            )

    resolved_target = (
        server_config.DATA_DIR if target_data_dir is None else os.fspath(target_data_dir)
    )
    if _paths_overlap(resolved_dir, resolved_target):
        raise DataMigrationError(
            "現在のデータ保存先と同じフォルダ、または親子関係にあるフォルダは指定できません。"
        )

    if _contains_any_symlink(resolved_dir):
        raise DataMigrationError(
            "移行元フォルダ内にシンボリックリンクが含まれているため取り込めません。"
        )

    return os.path.abspath(resolved_dir)


def discover_migration_candidates(
    base_dir: str | os.PathLike[str] | None = None,
    target_data_dir: str | os.PathLike[str] | None = None,
) -> list[dict[str, Any]]:
    """旧 `data/` 候補を読み取り専用で探索し、最新更新日時降順で返す (Issue #231 §7.1)。

    探索範囲:
    1. `<BASE_DIR>/data/`（同一フォルダに旧 `data/` が残っている場合）
    2. `<BASE_DIR>` の親ディレクトリ直下の兄弟フォルダ（`obs-widgets*` / `OBS_Widgets*`、
       深度 1 限定、シンボリックリンク除外）のうち `data/` 配下に既知設定ファイルを含むもの
    """
    root = server_config.BASE_DIR if base_dir is None else os.path.abspath(os.fspath(base_dir))
    target = (
        server_config.DATA_DIR
        if target_data_dir is None
        else os.path.abspath(os.fspath(target_data_dir))
    )

    raw_candidates: list[str] = []
    local_data = os.path.join(root, "data")
    if not os.path.islink(local_data) and os.path.isdir(local_data):
        raw_candidates.append(local_data)

    parent_dir = os.path.dirname(root)
    if parent_dir and os.path.isdir(parent_dir):
        try:
            with os.scandir(parent_dir) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            entries = []
        for entry in entries:
            try:
                if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            lower_name = entry.name.lower()
            if not any(lower_name.startswith(pfx) for pfx in _SIBLING_DIR_PREFIXES):
                continue
            cand_data = os.path.join(entry.path, "data")
            try:
                if os.path.islink(cand_data) or not os.path.isdir(cand_data):
                    continue
            except OSError:
                continue
            raw_candidates.append(cand_data)

    seen_real: set[str] = set()
    results: list[dict[str, Any]] = []
    for cand in raw_candidates:
        try:
            real_key = os.path.normcase(os.path.realpath(cand))
        except OSError:
            continue
        if real_key in seen_real:
            continue
        seen_real.add(real_key)
        if _paths_overlap(cand, target):
            continue
        if _contains_any_symlink(cand):
            continue
        if not _has_known_user_data_items(cand):
            continue
        results.append(inspect_data_dir_candidate(cand))

    results.sort(key=lambda item: (-float(item["updated_at_ts"]), str(item["path"])))
    return results


def _collect_migratable_relative_files(source_dir: str) -> list[str]:
    """移行元 `data/` からコピー対象の通常ファイル相対パス一覧をソート済みで返す。"""
    rel_files: list[str] = []
    for cur_root, dirnames, filenames in os.walk(source_dir, followlinks=False):
        kept_dirs: list[str] = []
        for dname in sorted(dirnames):
            full_d = os.path.join(cur_root, dname)
            if os.path.islink(full_d):
                raise DataMigrationError(
                    "移行元フォルダ内にシンボリックリンクが含まれているため取り込めません。"
                )
            if dname.startswith("."):
                continue
            kept_dirs.append(dname)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            full_f = os.path.join(cur_root, fname)
            if os.path.islink(full_f):
                raise DataMigrationError(
                    "移行元フォルダ内にシンボリックリンクが含まれているため取り込めません。"
                )
            if _is_temp_or_corrupt_name(fname):
                continue
            try:
                st = os.stat(full_f)
            except OSError as exc:
                raise DataMigrationError("移行元ファイルの読み取りに失敗しました。") from exc
            if not stat.S_ISREG(st.st_mode):
                continue
            rel = os.path.relpath(full_f, source_dir)
            rel_files.append(rel)
    return rel_files


def _make_imported_log_collision_path(dst_path: str) -> str:
    """稼働中ログ（Windows `pythonw.exe` の `server.log` 等）を上書きしない別名パスを返す。"""
    stem, ext = os.path.splitext(dst_path)
    candidate = f"{stem}.imported{ext}" if ext else f"{dst_path}.imported"
    if not os.path.lexists(candidate):
        return candidate
    seq = 1
    while True:
        numbered = (
            f"{stem}.imported-{seq}{ext}" if ext else f"{dst_path}.imported-{seq}"
        )
        if not os.path.lexists(numbered):
            return numbered
        seq += 1


def _write_bytes_synced(dst_path: str, data: bytes, *, mode: int | None = None) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(dst_path)), exist_ok=True)
    with open(dst_path, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    if os.name == "posix" and mode is not None:
        try:
            os.chmod(dst_path, mode)
        except OSError:
            pass


def import_legacy_data_dir(
    source_path: object,
    *,
    base_dir: str | os.PathLike[str] | None = None,
    target_data_dir: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """承認された旧 `data/` を現行 `DATA_DIR` へ原子的にコピーし、移行元へマーカーを記録する。"""
    del base_dir  # API 対称性のため受領（パス解決自体は絶対パス検証に依拠）
    resolved_target = os.path.abspath(
        server_config.DATA_DIR if target_data_dir is None else os.fspath(target_data_dir)
    )

    with _DATA_MIGRATION_LOCK:
        source_dir = validate_and_resolve_manual_source_path(
            source_path, target_data_dir=resolved_target
        )
        candidate_info = inspect_data_dir_candidate(source_dir)
        if candidate_info["config_corrupt"]:
            raise DataMigrationCorruptSourceError(
                candidate_info["config_warning"]
                or "移行元の twitch_config.json が破損しているため取り込めません。"
            )

        if target_has_existing_user_data(resolved_target):
            raise DataMigrationConflictError(
                "現在のデータ保存先には既に設定が存在するため、上書き防止により取り込みを中止しました。"
            )

        rel_files = _collect_migratable_relative_files(source_dir)
        if not rel_files:
            raise DataMigrationError("移行元フォルダ内にコピー可能なファイルがありません。")

        target_parent = os.path.dirname(resolved_target)
        os.makedirs(target_parent, exist_ok=True)
        stage_dir = tempfile.mkdtemp(prefix=".data_import_stage_", dir=target_parent)
        marker_tmp_path: str | None = None
        migrated_at = _utc_now_iso()

        try:
            # 1. 全対象ファイルを同一ファイルシステム上のステージングへ完全コピー検証
            for rel in rel_files:
                src_file = os.path.join(source_dir, rel)
                staged_file = os.path.join(stage_dir, rel)
                with open(src_file, "rb") as fh:
                    raw = fh.read()
                lower_rel = rel.lower()
                is_sensitive = lower_rel.endswith(_SENSITIVE_FILE_EXTENSIONS) or rel.split(os.sep)[0] == "certs"
                file_mode = 0o600 if is_sensitive else 0o644
                _write_bytes_synced(staged_file, raw, mode=file_mode)

            # 2. 移行元への `.migrated_to_external` 書込可否も配置前に一時ファイルで検証 (ST-4)
            marker_payload = (
                json.dumps(
                    {
                        "migrated_at": migrated_at,
                        "target_data_dir": resolved_target,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n"
            ).encode("utf-8")
            m_fd, marker_tmp_path = tempfile.mkstemp(
                prefix=".migrated_to_external.", suffix=".tmp", dir=source_dir
            )
            with os.fdopen(m_fd, "wb") as m_fh:
                m_fh.write(marker_payload)
                m_fh.flush()
                os.fsync(m_fh.fileno())

            # 3. _CONFIG_LOCK 保持下で本番 DATA_DIR へ原子配置（途中失敗時はロールバック）
            with server_config._CONFIG_LOCK:
                if target_has_existing_user_data(resolved_target):
                    raise DataMigrationConflictError(
                        "現在のデータ保存先には既に設定が存在するため、上書き防止により取り込みを中止しました。"
                    )
                os.makedirs(resolved_target, exist_ok=True)
                target_cfg_path = os.path.join(resolved_target, "twitch_config.json")
                prev_bootstrap_cfg: bytes | None = None
                if os.path.isfile(target_cfg_path):
                    with open(target_cfg_path, "rb") as fh:
                        prev_bootstrap_cfg = fh.read()

                placed_files: list[str] = []
                overwritten_bootstrap = False
                tls_certs_imported = False
                try:
                    for rel in rel_files:
                        staged_file = os.path.join(stage_dir, rel)
                        rel_parts = rel.split(os.sep)
                        dst_file = os.path.join(resolved_target, rel)
                        if rel_parts[0] == "logs" and os.path.lexists(dst_file):
                            dst_file = _make_imported_log_collision_path(dst_file)
                        dst_parent = os.path.dirname(dst_file)
                        os.makedirs(dst_parent, exist_ok=True)
                        if os.name == "posix" and rel_parts[0] == "certs":
                            try:
                                os.chmod(os.path.join(resolved_target, "certs"), 0o700)
                            except OSError:
                                pass
                        is_cfg_overwrite = (
                            os.path.abspath(dst_file) == os.path.abspath(target_cfg_path)
                            and prev_bootstrap_cfg is not None
                        )
                        os.replace(staged_file, dst_file)
                        if is_cfg_overwrite:
                            overwritten_bootstrap = True
                        else:
                            placed_files.append(dst_file)
                        if rel_parts[0] == "certs":
                            tls_certs_imported = True

                    marker_final_path = os.path.join(source_dir, EXTERNAL_MIGRATION_MARKER)
                    os.replace(marker_tmp_path, marker_final_path)
                    marker_tmp_path = None
                except Exception:
                    for p in reversed(placed_files):
                        try:
                            if os.path.lexists(p):
                                os.remove(p)
                        except OSError:
                            pass
                    if overwritten_bootstrap and prev_bootstrap_cfg is not None:
                        try:
                            _write_bytes_synced(target_cfg_path, prev_bootstrap_cfg, mode=0o600)
                        except OSError:
                            pass
                    raise
                finally:
                    server_config._CONFIG_CACHE["key"] = None
        finally:
            if marker_tmp_path is not None:
                try:
                    if os.path.lexists(marker_tmp_path):
                        os.remove(marker_tmp_path)
                except OSError:
                    pass
            shutil.rmtree(stage_dir, ignore_errors=True)

        return {
            "status": "imported",
            "source_path": source_dir,
            "target_data_dir": resolved_target,
            "migrated_at": migrated_at,
            "copied_file_count": len(rel_files),
            "marker_path": os.path.join(source_dir, EXTERNAL_MIGRATION_MARKER),
            "tls_certs_imported": tls_certs_imported,
            "restart_recommended": tls_certs_imported,
            "summary": candidate_info["summary"],
        }

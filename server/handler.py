"""
HTTP リクエストハンドラモジュール (server/handler.py)
- 静的ファイル配信 (SimpleHTTPRequestHandler 継承) ＆ CORS / キャッシュ無効化ヘッダ付与
- GET / POST API エンドポイントのルーティング
"""

import copy
import hashlib
import html
import hmac
import ipaddress
import json
import math
import os
import posixpath
import re
import secrets
import sys
import select
import socket
import ssl
import threading
import time
import urllib.request
from datetime import datetime
import urllib.parse
from http.server import SimpleHTTPRequestHandler

from . import config as _server_config
try:
    from .comment_viewer_users import (
        delete_user as delete_comment_viewer_user,
        list_users as list_comment_viewer_users,
        record_visit as record_comment_viewer_visit,
        upsert_user as upsert_comment_viewer_user,
    )
    _COMMENT_VIEWER_USERS_ENABLED = True
except ImportError:
    delete_comment_viewer_user = None
    list_comment_viewer_users = None
    record_comment_viewer_visit = None
    upsert_comment_viewer_user = None
    _COMMENT_VIEWER_USERS_ENABLED = False
from .config import (
    PORT,
    TLS_PORT,
    BASE_DIR,
    DATA_DIR,
    INSTALL_MODE,
    DATA_DIR_MODE,
    SELF_UPDATE_SUPPORTED,
    SELF_UPDATE_DISABLED_REASON,
    SSL_CONTEXT,
    REQUIRED_SCOPES,
    OPTIONAL_PINNED_COMMENT_SCOPES,
    CATEGORY_PRESETS,
    DEFAULT_COMMENT_VIEWER_SETTINGS,
    OBS_WS_UPSTREAM_HOST,
    OBS_WS_UPSTREAM_PORT,
    CLIENT_WRITABLE_CONFIG_KEYS,
    ConfigCorruptError,
    load_twitch_config,
    get_twitch_config_status,
    get_explicit_enabled_widgets,
    detect_configured_widgets,
    resolve_wizard_initial_enabled,
    save_twitch_config,
    get_or_create_api_token,
    read_env_local_obs_password,
    read_env_local_obs_names,
    validate_client_obs_config_updates,
    validate_obs_ws_port,
    validate_obs_password,
    DEFAULT_ENABLED_WIDGETS,
    DEFAULT_WIDGET_STYLES,
    DEFAULT_KEYBOARD_BGM_FADE_MS,
)
try:
    from .version import APP_VERSION
except ImportError:
    APP_VERSION = "1.3.1"

try:
    from .data_migration import (
        DataMigrationConflictError,
        DataMigrationCorruptSourceError,
        DataMigrationError,
        DataMigrationNotFoundError,
        discover_migration_candidates,
        import_legacy_data_dir,
        inspect_data_dir_candidate,
        target_has_existing_user_data,
        validate_and_resolve_manual_source_path,
    )
    _DATA_MIGRATION_ENABLED = True
except ImportError as e:
    if os.path.isfile(os.path.join(BASE_DIR, "server", "data_migration.py")):
        print(
            f"[handler] 警告: server/data_migration.py は存在しますが import に失敗しました"
            f" (データ移行 API は無効化されます): {e}",
            file=sys.stderr,
        )
    DataMigrationError = ValueError
    DataMigrationConflictError = ValueError
    DataMigrationCorruptSourceError = ValueError
    DataMigrationNotFoundError = ValueError
    discover_migration_candidates = None
    import_legacy_data_dir = None
    inspect_data_dir_candidate = None
    target_has_existing_user_data = None
    validate_and_resolve_manual_source_path = None
    _DATA_MIGRATION_ENABLED = False

try:
    from .updater import (
        UpdaterError,
        get_updater_status,
        prepare_and_launch_rollback,
        prepare_and_launch_update,
        validate_no_arbitrary_url_keys,
    )
    _UPDATER_ENABLED = True
except ImportError as e:
    if os.path.isfile(os.path.join(BASE_DIR, "server", "updater.py")):
        print(
            f"[handler] 警告: server/updater.py は存在しますが import に失敗しました"
            f" (自己アップデーター API は無効化されます): {e}",
            file=sys.stderr,
        )
    UpdaterError = Exception
    get_updater_status = None
    prepare_and_launch_rollback = None
    prepare_and_launch_update = None
    validate_no_arbitrary_url_keys = None
    _UPDATER_ENABLED = False

try:
    from .obs_ws import (
        ObsWebSocketClient as _ObsWebSocketClient,
        ObsWsError as _ObsWsError,
    )
    _OBS_WS_CLIENT_ENABLED = True
except ImportError as e:
    if os.path.isfile(os.path.join(BASE_DIR, "server", "obs_ws.py")):
        print(
            f"[handler] 警告: server/obs_ws.py は存在しますが import に失敗しました"
            f" (OBS 接続テスト API は無効化されます): {e}",
            file=sys.stderr,
        )
    _ObsWebSocketClient = None
    _ObsWsError = Exception
    _OBS_WS_CLIENT_ENABLED = False

try:
    from . import ws_server as _ws_server
except ImportError as e:
    if os.path.isfile(os.path.join(BASE_DIR, "server", "ws_server.py")):
        print(
            f"[handler] 警告: server/ws_server.py は存在しますが import に失敗しました"
            f" (OBS Hub WebSocket API は無効化されます): {e}",
            file=sys.stderr,
        )
    _ws_server = None

try:
    from .obs_hub import (
        ALLOWED_BATCH_EXECUTION_TYPES as _ALLOWED_BATCH_EXECUTION_TYPES,
        ALLOWED_HUB_COMMANDS as _ALLOWED_HUB_COMMANDS,
        DEFAULT_COMMAND_TIMEOUT_MS as _DEFAULT_HUB_COMMAND_TIMEOUT_MS,
        MAX_COMMAND_TIMEOUT_MS as _MAX_HUB_COMMAND_TIMEOUT_MS,
        MAX_HUB_BATCH_REQUESTS as _MAX_HUB_BATCH_REQUESTS,
        MIN_COMMAND_TIMEOUT_MS as _MIN_HUB_COMMAND_TIMEOUT_MS,
        OBS_HUB_HEARTBEAT_SEC as _OBS_HUB_HEARTBEAT_SEC,
        ObsHubCommandError as _ObsHubCommandError,
        classify_obs_error as _classify_obs_error,
        make_hub_error as _make_hub_error,
        start_obs_hub as _start_obs_hub,
        stop_obs_hub as _stop_obs_hub,
        get_obs_hub_snapshot as _get_obs_hub_snapshot,
        send_obs_hub_command as _send_obs_hub_command,
        send_obs_hub_batch as _send_obs_hub_batch,
        request_obs_hub_reconnect as _request_obs_hub_reconnect,
        notify_obs_hub_config_changed as _notify_obs_hub_config_changed,
        open_obs_hub_stream as _open_obs_hub_stream,
        close_obs_hub_stream as _close_obs_hub_stream,
        open_obs_hub_ws_stream as _open_obs_hub_ws_stream,
        close_obs_hub_ws_stream as _close_obs_hub_ws_stream,
        is_obs_hub_running as _is_obs_hub_running,
        is_obs_hub_stopped as _is_obs_hub_stopped,
    )
    _OBS_HUB_ENABLED = True
except ImportError as e:
    if os.path.isfile(os.path.join(BASE_DIR, "server", "obs_hub.py")):
        print(
            f"[handler] 警告: server/obs_hub.py は存在しますが import に失敗しました"
            f" (OBS Hub API は無効化されます): {e}",
            file=sys.stderr,
        )
    _ALLOWED_BATCH_EXECUTION_TYPES = frozenset({-1, 0, 1, 2})
    _ALLOWED_HUB_COMMANDS = frozenset()
    _DEFAULT_HUB_COMMAND_TIMEOUT_MS = 4000
    _MAX_HUB_COMMAND_TIMEOUT_MS = 15000
    _MAX_HUB_BATCH_REQUESTS = 32
    _MIN_HUB_COMMAND_TIMEOUT_MS = 500
    _OBS_HUB_HEARTBEAT_SEC = 15.0
    _ObsHubCommandError = Exception
    _classify_obs_error = None
    _make_hub_error = None
    _start_obs_hub = None
    _stop_obs_hub = None
    _get_obs_hub_snapshot = None
    _send_obs_hub_command = None
    _send_obs_hub_batch = None
    _request_obs_hub_reconnect = None
    _notify_obs_hub_config_changed = None
    _open_obs_hub_stream = None
    _close_obs_hub_stream = None
    _open_obs_hub_ws_stream = None
    _close_obs_hub_ws_stream = None
    _is_obs_hub_running = None
    _is_obs_hub_stopped = None
    _OBS_HUB_ENABLED = False

# OBS スクリーンショット単発 API (POST /api/obs/screenshot, Issue #208 Phase 2c-Public)
# Hub 汎用キューを占有させず独立単発 ObsWebSocketClient で実行し、サイズ・品質・同時実行数を制限する。
_OBS_SCREENSHOT_ALLOWED_FORMATS = frozenset({"jpeg", "png"})
_OBS_SCREENSHOT_MAX_WIDTH = 1920
_OBS_SCREENSHOT_MAX_HEIGHT = 1080
_OBS_SCREENSHOT_MIN_QUALITY = 1
_OBS_SCREENSHOT_MAX_QUALITY = 100
_OBS_SCREENSHOT_DEFAULT_TIMEOUT_MS = 4000
_OBS_SCREENSHOT_MIN_TIMEOUT_MS = 500
_OBS_SCREENSHOT_MAX_TIMEOUT_MS = 10000
_OBS_SCREENSHOT_MAX_CONCURRENT = 2
_obs_screenshot_semaphore = threading.BoundedSemaphore(_OBS_SCREENSHOT_MAX_CONCURRENT)

# OBS 接続状態プローブ API (GET /api/obs/status, Issue #184) のキャッシュ・singleflight
_OBS_STATUS_CACHE_TTL_SEC = 20.0
_OBS_STATUS_PROBE_TIMEOUT_SEC = 1.5
_obs_status_lock = threading.Lock()
_obs_status_cache_gen = 0
_obs_status_cache = {"key": None, "result": None, "expires_at": 0.0}
_obs_status_inflight = None


def _obs_status_cache_key(port, password):
    """キャッシュキーを生成する（平文パスワードをメモリ上のキーに保持しない）。"""
    pw_bytes = str(password or "").encode("utf-8")
    return (int(port), hashlib.sha256(pw_bytes).digest())


def _invalidate_obs_status_cache():
    """保存済み OBS 接続設定が変更されたときにプローブキャッシュを即時無効化する。"""
    global _obs_status_cache_gen
    with _obs_status_lock:
        _obs_status_cache_gen += 1
        _obs_status_cache["key"] = None
        _obs_status_cache["result"] = None
        _obs_status_cache["expires_at"] = 0.0
from .twitch_api import (
    validate_twitch_token,
    test_twitch_connection,
    twitch_request,
    get_broadcaster_id_by_login,
    register_eventsub_subscriptions,
    search_twitch_categories,
    resolve_twitch_user_avatar,
)
try:
    from .translator import translate_to_japanese
    _TRANSLATOR_ENABLED = True
except ImportError as e:
    if os.path.isfile(os.path.join(BASE_DIR, "server", "translator.py")):
        print(
            f"[handler] 警告: server/translator.py は存在しますが import に失敗しました"
            f" (翻訳機能は無効化されます): {e}",
            file=sys.stderr,
        )
    translate_to_japanese = None
    _TRANSLATOR_ENABLED = False

try:
    from .subtitle_lang import (
        get_current_subtitle_lang_status,
        update_subtitle_lang_state,
    )
    _SUBTITLE_LANG_ENABLED = True
except ImportError as e:
    if os.path.isfile(os.path.join(BASE_DIR, "server", "subtitle_lang.py")):
        print(
            f"[handler] 警告: server/subtitle_lang.py は存在しますが import に失敗しました"
            f" (字幕言語ステート機能は無効化されます): {e}",
            file=sys.stderr,
        )
    get_current_subtitle_lang_status = None
    update_subtitle_lang_state = None
    _SUBTITLE_LANG_ENABLED = False

try:
    from .away_state import (
        get_away_state as _get_away_state,
        set_away_state as _set_away_state,
        shutdown_away_reactors as _shutdown_away_reactors,
    )
    _AWAY_STATE_ENABLED = True
except ImportError as e:
    if os.path.isfile(os.path.join(BASE_DIR, "server", "away_state.py")):
        print(
            f"[handler] 警告: server/away_state.py は存在しますが import に失敗しました"
            f" (離席状態 API は無効化されます): {e}",
            file=sys.stderr,
        )
    _get_away_state = None
    _set_away_state = None
    _shutdown_away_reactors = None
    _AWAY_STATE_ENABLED = False

try:
    from .away_reactors import (
        start_away_reactors as _start_away_reactors,
        stop_away_reactors as _stop_away_reactors,
    )
    _AWAY_REACTORS_ENABLED = True
except ImportError as e:
    if os.path.isfile(os.path.join(BASE_DIR, "server", "away_reactors.py")):
        print(
            f"[handler] 警告: server/away_reactors.py は存在しますが import に失敗しました"
            f" (離席状態リアクタは無効化されます): {e}",
            file=sys.stderr,
        )
    _start_away_reactors = None
    _stop_away_reactors = None
    _AWAY_REACTORS_ENABLED = False

try:
    from .tts_state import (
        get_tts_status as _get_tts_status,
        update_tts_state as _update_tts_state,
    )
    _TTS_STATE_ENABLED = True
except ImportError as e:
    if os.path.isfile(os.path.join(BASE_DIR, "server", "tts_state.py")):
        print(
            f"[handler] 警告: server/tts_state.py は存在しますが import に失敗しました"
            f" (TTS 読み上げ状態 API は無効化されます): {e}",
            file=sys.stderr,
        )
    _get_tts_status = None
    _update_tts_state = None
    _TTS_STATE_ENABLED = False

try:
    from .chatcanvas import (
        MAX_IMAGE_BYTES as _MAX_CHATCANVAS_IMAGE_BYTES,
        ImageTooLargeError as _ChatCanvasImageTooLargeError,
        get_state as _get_chatcanvas_state,
        get_image as _get_chatcanvas_image,
        share_image as _share_chatcanvas_image,
        unshare_image as _unshare_chatcanvas_image,
        register_stream as _register_chatcanvas_stream,
        unregister_stream as _unregister_chatcanvas_stream,
        wait_stream_update as _wait_chatcanvas_stream_update,
        is_stopped as _is_chatcanvas_stopped,
        stop as _stop_chatcanvas,
    )
    _CHATCANVAS_ENABLED = True
except ImportError as e:
    if os.path.isfile(os.path.join(BASE_DIR, "server", "chatcanvas.py")):
        print(
            f"[handler] 警告: server/chatcanvas.py は存在しますが import に失敗しました"
            f" (ChatCanvas 機能は無効化されます): {e}",
            file=sys.stderr,
        )
    _MAX_CHATCANVAS_IMAGE_BYTES = 10 * 1024 * 1024
    _ChatCanvasImageTooLargeError = None
    _get_chatcanvas_state = None
    _get_chatcanvas_image = None
    _share_chatcanvas_image = None
    _unshare_chatcanvas_image = None
    _register_chatcanvas_stream = None
    _unregister_chatcanvas_stream = None
    _wait_chatcanvas_stream_update = None
    _is_chatcanvas_stopped = None
    _stop_chatcanvas = None
    _CHATCANVAS_ENABLED = False

try:
    from .stream_prep import (
        StreamPrepValidationError as _StreamPrepValidationError,
        apply_stream_prep as _apply_stream_prep,
        execute_pinned_comment_action as _execute_stream_prep_pinned_comment,
        get_stream_prep_diagnostics as _get_stream_prep_diagnostics,
        get_stream_prep_state as _get_stream_prep_state,
        record_recent_category as _record_stream_prep_recent_category,
        start_stream_prep_auto_pin as _start_stream_prep_auto_pin,
        stop_stream_prep_auto_pin as _stop_stream_prep_auto_pin,
        update_stream_prep_config as _update_stream_prep_config,
    )
    _STREAM_PREP_ENABLED = True
except ImportError as e:
    if os.path.isfile(os.path.join(BASE_DIR, "server", "stream_prep.py")):
        print(
            f"[handler] 警告: server/stream_prep.py は存在しますが import に失敗しました"
            f" (配信準備補助ボード API は無効化されます): {e}",
            file=sys.stderr,
        )
    _StreamPrepValidationError = ValueError
    _apply_stream_prep = None
    _execute_stream_prep_pinned_comment = None
    _get_stream_prep_diagnostics = None
    _get_stream_prep_state = None
    _record_stream_prep_recent_category = None
    _start_stream_prep_auto_pin = None
    _stop_stream_prep_auto_pin = None
    _update_stream_prep_config = None
    _STREAM_PREP_ENABLED = False

from .voicevox import (
    fetch_voicevox_speakers,
    synthesize_voicevox_wav,
    validate_voicevox_text,
    validate_voicevox_url
)
from .youtube_chat import YOUTUBE_MANAGER, validate_youtube_handle
try:
    from .youtube_live_api import (
        YOUTUBE_REDIRECT_URI as _YOUTUBE_REDIRECT_URI,
        YouTubeLiveApiError as _YouTubeLiveApiError,
        build_authorization_url as _yt_build_authorization_url,
        create_and_bind_broadcast as _yt_create_and_bind_broadcast,
        exchange_authorization_code as _yt_exchange_authorization_code,
        get_youtube_live_status as _get_youtube_live_status,
        inspect_client_secret as _yt_inspect_client_secret,
        list_channel_streams as _yt_list_channel_streams,
        save_client_secret as _yt_save_client_secret,
        select_stream as _yt_select_stream,
        test_youtube_live_connection as _yt_test_connection,
    )
    _YOUTUBE_LIVE_API_ENABLED = True
except ImportError as e:
    if os.path.isfile(os.path.join(BASE_DIR, "server", "youtube_live_api.py")):
        print(
            f"[handler] 警告: server/youtube_live_api.py は存在しますが import に失敗しました"
            f" (YouTube 枠作成 API は無効化されます): {e}",
            file=sys.stderr,
        )
    _YOUTUBE_REDIRECT_URI = "http://localhost:8080/api/youtube/callback"
    _YouTubeLiveApiError = None
    _yt_build_authorization_url = None
    _yt_create_and_bind_broadcast = None
    _yt_exchange_authorization_code = None
    _get_youtube_live_status = None
    _yt_inspect_client_secret = None
    _yt_list_channel_streams = None
    _yt_save_client_secret = None
    _yt_select_stream = None
    _yt_test_connection = None
    _YOUTUBE_LIVE_API_ENABLED = False
try:
    from .twitcasting_chat import (
        TWITCASTING_MANAGER as _TWITCASTING_MANAGER,
        TwitCastingApiError as _TwitCastingApiError,
        build_twitcasting_authorization_url as _tc_build_authorization_url,
        build_twitcasting_redirect_uri as _tc_build_redirect_uri,
        exchange_twitcasting_code as _tc_exchange_code,
        test_twitcasting_connection as _tc_test_connection,
        validate_twitcasting_user_id as _validate_twitcasting_user_id,
        verify_twitcasting_credentials as _tc_verify_credentials,
    )
    _TWITCASTING_ENABLED = True
except ImportError as e:
    if os.path.isfile(os.path.join(BASE_DIR, "server", "twitcasting_chat.py")):
        print(
            f"[handler] 警告: server/twitcasting_chat.py は存在しますが import に失敗しました"
            f" (ツイキャス機能は無効化されます): {e}",
            file=sys.stderr,
        )
    _TWITCASTING_MANAGER = None
    _TwitCastingApiError = None
    _tc_build_authorization_url = None
    _tc_build_redirect_uri = None
    _tc_exchange_code = None
    _tc_test_connection = None
    _validate_twitcasting_user_id = None
    _tc_verify_credentials = None
    _TWITCASTING_ENABLED = False
from .event_log import log_event
from .feed_log import is_off_stream_comments_enabled as feed_log_off_stream_comments_enabled
from .feed_log import record_events as feed_log_record_events
from .feed_log import session_open as feed_log_session_open
from .extensions import (
    discover_static_mounts,
    get_extension_module_path,
    import_symbols,
    load_optional_module,
    resolve_extensions_dir,
    translate_extension_path,
)

# /api/status での Twitch API 検証結果の短期キャッシュ (Issue #51)
_STATUS_VALIDATION_CACHE_TTL_SEC = 60.0
_STATUS_VALIDATION_CACHE_LOCK = threading.Lock()
_STATUS_VALIDATION_CACHE = {
    "key": None,
    "expires_at": 0.0,
    "token_info": None,
    "channel_info": None,
    "broadcaster_id": "",
}
# /api/stream-prep/pinned-comment/auth-status 専用の短期キャッシュ（/api/status の channel_info を破壊しない）
_PINNED_AUTH_CACHE = {
    "key": None,
    "expires_at": 0.0,
    "token_info": None,
}


def _invalidate_twitch_status_cache():
    """Twitch トークン・設定更新時に検証キャッシュを即時無効化する。"""
    with _STATUS_VALIDATION_CACHE_LOCK:
        _STATUS_VALIDATION_CACHE["expires_at"] = 0.0
        _PINNED_AUTH_CACHE["expires_at"] = 0.0


def _build_pinned_auth_response(token_info, *, cached):
    valid = bool(token_info.get("valid")) if isinstance(token_info, dict) else False
    if valid:
        if isinstance(token_info.get("missing_optional_scopes"), list):
            missing_opt = list(token_info["missing_optional_scopes"])
        else:
            scopes = token_info.get("scopes") or []
            missing_opt = [s for s in OPTIONAL_PINNED_COMMENT_SCOPES if s not in scopes]
        authorized = len(missing_opt) == 0
        error_type = ""
    else:
        missing_opt = list(OPTIONAL_PINNED_COMMENT_SCOPES)
        authorized = False
        error_type = str(token_info.get("error_type") or "") if isinstance(token_info, dict) else ""
        if not error_type and isinstance(token_info, dict) and not token_info.get("error"):
            error_type = "auth_error"
    return {
        "status": "ok",
        "linked": True,
        "token_valid": valid,
        "pinned_comment_authorized": authorized,
        "missing_optional_scopes": missing_opt,
        "optional_scopes": list(OPTIONAL_PINNED_COMMENT_SCOPES),
        "error_type": error_type,
        "cached": bool(cached),
    }


def _get_cached_pinned_auth_status(config):
    """キャッシュが有効な場合のみ非秘密の固定コメント認可状態を返す（外部 API 未呼出）。"""
    if not isinstance(config, dict) or not (config.get("client_id") and config.get("access_token")):
        return None
    cache_key = (
        config.get("access_token", ""),
        config.get("client_id", ""),
        config.get("broadcaster_id", ""),
        config.get("channel_name", ""),
    )
    now = time.monotonic()
    with _STATUS_VALIDATION_CACHE_LOCK:
        if (
            _STATUS_VALIDATION_CACHE["key"] == cache_key
            and now < _STATUS_VALIDATION_CACHE["expires_at"]
            and _STATUS_VALIDATION_CACHE["token_info"] is not None
        ):
            return _build_pinned_auth_response(
                copy.deepcopy(_STATUS_VALIDATION_CACHE["token_info"]),
                cached=True,
            )
        if (
            _PINNED_AUTH_CACHE["key"] == cache_key
            and now < _PINNED_AUTH_CACHE["expires_at"]
            and _PINNED_AUTH_CACHE["token_info"] is not None
        ):
            return _build_pinned_auth_response(
                copy.deepcopy(_PINNED_AUTH_CACHE["token_info"]),
                cached=True,
            )
    return None


def _get_twitch_pinned_auth_status(force_refresh=False):
    """固定コメント用の任意スコープ認可状態を取得する（_STATUS_VALIDATION_CACHE 優先参照）。"""
    config = load_twitch_config()
    linked = bool(config.get("client_id") and config.get("access_token"))
    if not linked:
        return {
            "status": "ok",
            "linked": False,
            "token_valid": False,
            "pinned_comment_authorized": False,
            "missing_optional_scopes": list(OPTIONAL_PINNED_COMMENT_SCOPES),
            "optional_scopes": list(OPTIONAL_PINNED_COMMENT_SCOPES),
            "error_type": "",
            "cached": False,
        }

    if not force_refresh:
        cached_res = _get_cached_pinned_auth_status(config)
        if cached_res is not None:
            return cached_res

    token_info = validate_twitch_token(config)
    fresh_cfg = load_twitch_config()
    cache_key = (
        fresh_cfg.get("access_token", ""),
        fresh_cfg.get("client_id", ""),
        fresh_cfg.get("broadcaster_id", ""),
        fresh_cfg.get("channel_name", ""),
    )
    with _STATUS_VALIDATION_CACHE_LOCK:
        _PINNED_AUTH_CACHE["key"] = cache_key
        _PINNED_AUTH_CACHE["expires_at"] = time.monotonic() + _STATUS_VALIDATION_CACHE_TTL_SEC
        _PINNED_AUTH_CACHE["token_info"] = copy.deepcopy(token_info)
    return _build_pinned_auth_response(token_info, cached=False)

# --- 拡張ディレクトリ機構 (Issue #220 / #222) ---
# 環境変数 OBS_WIDGETS_EXTENSIONS_DIR (絶対パス) が指定されていればそれを優先し、
# 未設定時は BASE_DIR/extensions/ が存在すればデフォルトとして使用する（空文字は明示的な無効化）。
# 公開側ツリー外の静的ディレクトリと任意モジュール (server_modules/<name>.py) を読み込む。
_EXTENSIONS_DIR = resolve_extensions_dir(base_dir=BASE_DIR)
_EXTENSION_STATIC_MOUNTS = discover_static_mounts(BASE_DIR, _EXTENSIONS_DIR)

# --- Controller 系モジュールの任意 import (Issue #150 PR-3 / Issue #220) ---
# 配布パッケージ (CommentViewer セット) には Controller 系の4モジュール
# (launcher / browser_refresh / display_recapture / controller_status) を
# 含めないため、import の成否がそのまま有効/無効の信号になる。
# 環境変数 OBS_WIDGETS_SERVER_PROFILE=commentviewer を指定すると、ファイルが
# 存在する開発環境でも無効状態を再現できる。
# 無効時の各エンドポイントの振る舞いは設計 (Issue #150) どおり:
# - POST /api/launcher/action の page_ready だけは 200 で受け流し、他は 404
# - GET /api/launcher/status・/api/heartbeat は 404
#   （POST /api/twitch/set-category・set-title は公開側コア API として常時有効）
# - GET /api/config の LAN 情報は空で返し、字幕言語取得時のハートビート記録は
#   何もしない
# - ルートのリダイレクト先は /Controller/ でなく /CommentViewer/ になる
_SERVER_PROFILE = os.environ.get("OBS_WIDGETS_SERVER_PROFILE", "").strip().lower()
_CONTROLLER_FORCED_OFF = _SERVER_PROFILE == "commentviewer"


def _warn_controller_import_error(module_name, exc, *, check_extension=True):
    """Controller 系モジュールの import 失敗時の警告 (Issue #150 PR-3 / Issue #220)。

    配布構成でファイル自体が無いのは正常な無効化だが、BASE_DIR/server/ または
    拡張側 server_modules/ にファイルが存在するのに import に失敗した場合は
    開発環境側の不具合（import 名の誤り等）の可能性が高いため、無言で無効化せず
    標準エラーへ警告を出す（サーバー自体は継続する）。
    """
    if _CONTROLLER_FORCED_OFF:
        return
    if os.path.isfile(os.path.join(BASE_DIR, "server", f"{module_name}.py")):
        print(f"[handler] 警告: server/{module_name}.py は存在しますが import に失敗しました"
              f" (Controller 系機能は無効化されます): {exc}", file=sys.stderr)
        return
    if check_extension:
        ext_path = get_extension_module_path(module_name, _EXTENSIONS_DIR)
        if ext_path:
            print(f"[handler] 警告: {ext_path} は存在しますが import に失敗しました"
                  f" (Controller 系機能は無効化されます): {exc}", file=sys.stderr)


# launcher が browser_refresh / display_recapture を参照するため、依存順に読み込む。
try:
    if _CONTROLLER_FORCED_OFF:
        raise ImportError("controller modules disabled by OBS_WIDGETS_SERVER_PROFILE")
    _browser_refresh_mod = load_optional_module(
        "browser_refresh", base_dir=BASE_DIR, extensions_dir=_EXTENSIONS_DIR
    )
    (_note_page_ready,) = import_symbols(_browser_refresh_mod, ("note_page_ready",))
except ImportError as e:
    _warn_controller_import_error("browser_refresh", e)
    _note_page_ready = None

try:
    if _CONTROLLER_FORCED_OFF:
        raise ImportError("controller modules disabled by OBS_WIDGETS_SERVER_PROFILE")
    load_optional_module(
        "display_recapture", base_dir=BASE_DIR, extensions_dir=_EXTENSIONS_DIR
    )
except ImportError as e:
    _warn_controller_import_error("display_recapture", e)

_loading_controller_module = "launcher"
try:
    if _CONTROLLER_FORCED_OFF:
        raise ImportError("controller modules disabled by OBS_WIDGETS_SERVER_PROFILE")
    _launcher_mod = load_optional_module(
        "launcher", base_dir=BASE_DIR, extensions_dir=_EXTENSIONS_DIR
    )
    (execute_launcher_action,) = import_symbols(_launcher_mod, ("execute_launcher_action",))
    _loading_controller_module = "controller_status"
    _controller_status_mod = load_optional_module(
        "controller_status", base_dir=BASE_DIR, extensions_dir=_EXTENSIONS_DIR
    )
    (
        record_heartbeat,
        get_lan_network_info,
        get_all_launcher_status,
    ) = import_symbols(
        _controller_status_mod,
        ("record_heartbeat", "get_lan_network_info", "get_all_launcher_status"),
    )
    _CONTROLLER_ENABLED = True
except ImportError as e:
    _warn_controller_import_error(_loading_controller_module, e)
    execute_launcher_action = None
    record_heartbeat = None
    get_lan_network_info = None
    get_all_launcher_status = None
    _CONTROLLER_ENABLED = False

try:
    if _CONTROLLER_FORCED_OFF:
        raise ImportError("controller modules disabled by OBS_WIDGETS_SERVER_PROFILE")
    _avatar_layouts_mod = load_optional_module(
        "avatar_layouts", base_dir=BASE_DIR, extensions_dir=_EXTENSIONS_DIR
    )
    (
        _load_avatar_layouts,
        _save_avatar_layouts,
    ) = import_symbols(_avatar_layouts_mod, ("load_avatar_layouts", "save_avatar_layouts"))
    _AVATAR_LAYOUTS_ENABLED = True
except ImportError as e:
    _warn_controller_import_error("avatar_layouts", e)
    _load_avatar_layouts = None
    _save_avatar_layouts = None
    _AVATAR_LAYOUTS_ENABLED = False

# pngtuber_audio は公開側モジュールのため拡張ディレクトリ対象外 (Issue #220)
try:
    if _CONTROLLER_FORCED_OFF:
        raise ImportError("controller modules disabled by OBS_WIDGETS_SERVER_PROFILE")
    from .pngtuber_audio import (
        IMAGE_SLOTS as _PNGTUBER_IMAGE_SLOTS,
        MAX_PNGTUBER_IMAGE_BYTES as _MAX_PNGTUBER_IMAGE_BYTES,
        get_pngtuber_level as _get_pngtuber_level,
        get_pngtuber_client_config as _get_pngtuber_client_config,
        resolve_pngtuber_image_file as _resolve_pngtuber_image_file,
        register_pngtuber_stream as _register_pngtuber_stream,
        unregister_pngtuber_stream as _unregister_pngtuber_stream,
        wait_pngtuber_stream_update as _wait_pngtuber_stream_update,
        is_pngtuber_stopped as _is_pngtuber_stopped,
        save_pngtuber_config as _save_pngtuber_config,
        save_pngtuber_image_upload as _save_pngtuber_image_upload,
        list_pngtuber_images as _list_pngtuber_images,
        list_obs_audio_inputs as _list_obs_audio_inputs,
    )
    _PNGTUBER_ENABLED = True
except ImportError as e:
    _warn_controller_import_error("pngtuber_audio", e, check_extension=False)
    _PNGTUBER_IMAGE_SLOTS = ()
    _MAX_PNGTUBER_IMAGE_BYTES = 10 * 1024 * 1024
    _get_pngtuber_level = None
    _get_pngtuber_client_config = None
    _resolve_pngtuber_image_file = None
    _register_pngtuber_stream = None
    _unregister_pngtuber_stream = None
    _wait_pngtuber_stream_update = None
    _is_pngtuber_stopped = None
    _save_pngtuber_config = None
    _save_pngtuber_image_upload = None
    _list_pngtuber_images = None
    _list_obs_audio_inputs = None
    _PNGTUBER_ENABLED = False

try:
    if _CONTROLLER_FORCED_OFF:
        raise ImportError("controller modules disabled by OBS_WIDGETS_SERVER_PROFILE")
    _pngtuber_mic_assignment_mod = load_optional_module(
        "pngtuber_mic_assignment", base_dir=BASE_DIR, extensions_dir=_EXTENSIONS_DIR
    )
    (
        _get_pngtuber_mic_assignment,
        _update_pngtuber_mic_assignment,
    ) = import_symbols(
        _pngtuber_mic_assignment_mod,
        ("get_pngtuber_mic_assignment", "update_pngtuber_mic_assignment"),
    )
    _PNGTUBER_MIC_ASSIGNMENT_ENABLED = True
except ImportError as e:
    _warn_controller_import_error("pngtuber_mic_assignment", e)
    _get_pngtuber_mic_assignment = None
    _update_pngtuber_mic_assignment = None
    _PNGTUBER_MIC_ASSIGNMENT_ENABLED = False

try:
    if _CONTROLLER_FORCED_OFF:
        raise ImportError("controller modules disabled by OBS_WIDGETS_SERVER_PROFILE")
    _cubase_bridge_mod = load_optional_module(
        "cubase_bridge", base_dir=BASE_DIR, extensions_dir=_EXTENSIONS_DIR
    )
    (
        _ingest_cubase_event,
        _get_cubase_state,
        _register_cubase_stream,
        _unregister_cubase_stream,
        _wait_cubase_stream_update,
        _is_cubase_stopped,
    ) = import_symbols(
        _cubase_bridge_mod,
        (
            "ingest_event",
            "get_state",
            "register_stream",
            "unregister_stream",
            "wait_stream_update",
            "is_stopped",
        ),
    )
    _clear_cubase_display = getattr(_cubase_bridge_mod, "clear_display", None)
    if not callable(_clear_cubase_display):
        _clear_cubase_display = None
    _CUBASE_BRIDGE_ENABLED = True
except ImportError as e:
    _warn_controller_import_error("cubase_bridge", e)
    _ingest_cubase_event = None
    _get_cubase_state = None
    _register_cubase_stream = None
    _unregister_cubase_stream = None
    _wait_cubase_stream_update = None
    _is_cubase_stopped = None
    _clear_cubase_display = None
    _CUBASE_BRIDGE_ENABLED = False

try:
    _voice_command_mod = load_optional_module(
        "voice_command", base_dir=BASE_DIR, extensions_dir=_EXTENSIONS_DIR
    )
    (
        _load_voice_command_config,
        _save_voice_command_config,
        _get_voice_command_obs_resources,
        _get_voice_command_history,
        _process_voice_command_utterance,
    ) = import_symbols(
        _voice_command_mod,
        (
            "load_voice_command_config",
            "save_voice_command_config",
            "get_obs_resources",
            "get_history",
            "process_utterance",
        ),
    )
    _VOICE_COMMAND_ENABLED = True
except ImportError as e:
    _warn_controller_import_error("voice_command", e, check_extension=False)
    _load_voice_command_config = None
    _save_voice_command_config = None
    _get_voice_command_obs_resources = None
    _get_voice_command_history = None
    _process_voice_command_utterance = None
    _VOICE_COMMAND_ENABLED = False

try:
    if _CONTROLLER_FORCED_OFF:
        raise ImportError("controller modules disabled by OBS_WIDGETS_SERVER_PROFILE")
    _subtitle_mute_link_mod = load_optional_module(
        "subtitle_mute_link", base_dir=BASE_DIR, extensions_dir=_EXTENSIONS_DIR
    )
    (_start_subtitle_mute_link,) = import_symbols(
        _subtitle_mute_link_mod, ("start_subtitle_mute_link",)
    )
    if not callable(_start_subtitle_mute_link):
        raise ImportError("start_subtitle_mute_link is not callable")
    _reconfigure_subtitle_mute_link = getattr(
        _subtitle_mute_link_mod, "reconfigure_subtitle_mute_link", None
    )
    if not callable(_reconfigure_subtitle_mute_link):
        _reconfigure_subtitle_mute_link = None
    _stop_subtitle_mute_link = getattr(
        _subtitle_mute_link_mod, "stop_subtitle_mute_link", None
    )
    if not callable(_stop_subtitle_mute_link):
        _stop_subtitle_mute_link = None
    _SUBTITLE_MUTE_LINK_ENABLED = True
except ImportError as e:
    _warn_controller_import_error("subtitle_mute_link", e)
    _start_subtitle_mute_link = None
    _reconfigure_subtitle_mute_link = None
    _stop_subtitle_mute_link = None
    _SUBTITLE_MUTE_LINK_ENABLED = False


def start_optional_modules():
    """読み込みに成功した常駐型の任意モジュールを起動する (Issue #37)。

    起動に失敗した場合も標準エラーへ警告を出すのみで、サーバー全体の起動を妨げない。
    """
    if _OBS_HUB_ENABLED and callable(_start_obs_hub):
        try:
            _start_obs_hub()
        except Exception as e:
            print(
                f"[handler] 警告: obs_hub の起動に失敗しました"
                f" (サーバー起動は継続します): {e}",
                file=sys.stderr,
            )
    if _STREAM_PREP_ENABLED and callable(_start_stream_prep_auto_pin):
        try:
            _start_stream_prep_auto_pin()
        except Exception as e:
            print(
                f"[handler] 警告: stream_prep 自動固定コメントの起動に失敗しました"
                f" (サーバー起動は継続します): {e}",
                file=sys.stderr,
            )
    if _AWAY_REACTORS_ENABLED and callable(_start_away_reactors):
        try:
            _start_away_reactors()
        except Exception as e:
            print(
                f"[handler] 警告: away_reactors の起動に失敗しました"
                f" (サーバー起動は継続します): {e}",
                file=sys.stderr,
            )
    if _SUBTITLE_MUTE_LINK_ENABLED and callable(_start_subtitle_mute_link):
        try:
            _start_subtitle_mute_link()
        except Exception as e:
            print(
                f"[handler] 警告: subtitle_mute_link の起動に失敗しました"
                f" (サーバー起動は継続します): {e}",
                file=sys.stderr,
            )


def stop_optional_modules():
    """読み込み済みの常駐型任意モジュールを停止する (Issue #39)。"""
    if _SUBTITLE_MUTE_LINK_ENABLED and callable(_stop_subtitle_mute_link):
        try:
            _stop_subtitle_mute_link()
        except Exception:
            pass
    if _AWAY_REACTORS_ENABLED and callable(_stop_away_reactors):
        try:
            _stop_away_reactors()
        except Exception:
            pass
    if _AWAY_STATE_ENABLED and callable(_shutdown_away_reactors):
        try:
            _shutdown_away_reactors()
        except Exception:
            pass
    if _STREAM_PREP_ENABLED and callable(_stop_stream_prep_auto_pin):
        try:
            _stop_stream_prep_auto_pin()
        except Exception:
            pass
    if _OBS_HUB_ENABLED and callable(_stop_obs_hub):
        try:
            _stop_obs_hub()
        except Exception:
            pass
    if _CHATCANVAS_ENABLED and callable(_stop_chatcanvas):
        try:
            _stop_chatcanvas()
        except Exception:
            pass


def _settings_guide():
    """設定変更の入口の案内文 (OAuth エラー画面用)。"""
    if _CONTROLLER_ENABLED:
        return "Controller の「⚙️ Twitch設定」または統合管理画面 (/admin/#integrations) "
    return "統合管理画面 (/admin/#integrations) "


def _oauth_retry_guide_prefix():
    """認可のやり直し方法の案内文の前半 (OAuth エラー画面用)。

    後半は呼び出し側が持つ: state 不一致は「認可を最初からやり直してください」、
    チャンネル不一致は「認可をやり直してください」(従来文言をそのまま維持する)。
    """
    if _CONTROLLER_ENABLED:
        return "Controller の「⚙️ Twitch設定」または統合管理画面 (/admin/#integrations) から"
    return "統合管理画面 (/admin/#integrations) にある認可ボタンから"


_comment_viewer_status_lock = threading.Lock()
_comment_viewer_status = {
    "irc": "unknown",
    "eventsub": "unknown",
    "voicevox": "unknown",
    "translate": "unknown",
    "scope_warning": False,
    "updated_at": 0.0,
}
_viewer_settings_seq = 0
_viewer_users_seq = 0
_viewer_command_seq = 0
_viewer_commands = []  # list of {"seq": int, "type": str, "testKind": str}
_VALID_VIEWER_STATUS_VALUES = ("unknown", "ok", "warn", "err")
_COMMENT_VIEWER_STATUS_TTL = 30.0


def _get_comment_viewer_status_snapshot():
    with _comment_viewer_status_lock:
        snap = dict(_comment_viewer_status)
        seq = _viewer_settings_seq
        users_seq = _viewer_users_seq
        commands = list(_viewer_commands)
    now = time.time()
    updated_at = float(snap.get("updated_at") or 0.0)
    alive = updated_at > 0.0 and (now - updated_at) <= _COMMENT_VIEWER_STATUS_TTL
    snap["alive"] = alive
    snap["stale"] = not alive
    snap["viewer_settings_seq"] = seq
    snap["users_seq"] = users_seq
    snap["commands"] = commands
    return snap


# --- Twitch OAuth の state 管理 (Issue #92) ---
# 認可開始時に推測困難な state を発行し、コールバックで一度だけ照合することで、
# 他者の認可コード／トークンを保存させられるログイン CSRF を防ぐ。
# 保持はサーバーのメモリ上のみ（再起動で消える。その場合は認可をやり直せばよい）。
_OAUTH_STATE_TTL = 600  # 秒
_OAUTH_STATE_MAX_ENTRIES = 64
_oauth_state_lock = threading.Lock()
_pending_oauth_states = {}  # state -> expires_timestamp


def _purge_expired_oauth_states(now):
    expired = [k for k, exp in _pending_oauth_states.items() if now > exp]
    for k in expired:
        del _pending_oauth_states[k]


def _issue_oauth_state():
    value = secrets.token_urlsafe(32)
    now = time.time()
    with _oauth_state_lock:
        _purge_expired_oauth_states(now)
        while len(_pending_oauth_states) >= _OAUTH_STATE_MAX_ENTRIES:
            oldest_key = min(_pending_oauth_states, key=_pending_oauth_states.get)
            del _pending_oauth_states[oldest_key]
        _pending_oauth_states[value] = now + _OAUTH_STATE_TTL
    return value


def _consume_oauth_state(provided):
    """state を照合し、該当エントリを破棄する（一度だけ有効）。"""
    if not provided or not isinstance(provided, str):
        return False
    now = time.time()
    with _oauth_state_lock:
        _purge_expired_oauth_states(now)
        matched_key = None
        for key in _pending_oauth_states:
            if hmac.compare_digest(provided, key):
                matched_key = key
                break
        if matched_key is None:
            return False
        expires = _pending_oauth_states.pop(matched_key)
        return now <= expires


# --- YouTube OAuth の独立 state 管理 (Issue #92) ---
# Twitch 側の _pending_oauth_states とは別ストアに分離し、プロバイダ間の state 混同を防ぐ。
_youtube_oauth_state_lock = threading.Lock()
_pending_youtube_oauth_states = {}  # state -> expires_timestamp


def _purge_expired_youtube_oauth_states(now):
    expired = [k for k, exp in _pending_youtube_oauth_states.items() if now > exp]
    for k in expired:
        del _pending_youtube_oauth_states[k]


def _issue_youtube_oauth_state():
    value = secrets.token_urlsafe(32)
    now = time.time()
    with _youtube_oauth_state_lock:
        _purge_expired_youtube_oauth_states(now)
        while len(_pending_youtube_oauth_states) >= _OAUTH_STATE_MAX_ENTRIES:
            oldest_key = min(_pending_youtube_oauth_states, key=_pending_youtube_oauth_states.get)
            del _pending_youtube_oauth_states[oldest_key]
        _pending_youtube_oauth_states[value] = now + _OAUTH_STATE_TTL
    return value


def _consume_youtube_oauth_state(provided):
    """YouTube 用 state を照合し、該当エントリを破棄する（一度だけ有効）。"""
    if not provided or not isinstance(provided, str):
        return False
    now = time.time()
    with _youtube_oauth_state_lock:
        _purge_expired_youtube_oauth_states(now)
        matched_key = None
        for key in _pending_youtube_oauth_states:
            if hmac.compare_digest(provided, key):
                matched_key = key
                break
        if matched_key is None:
            return False
        expires = _pending_youtube_oauth_states.pop(matched_key)
        return now <= expires


# --- TwitCasting OAuth の独立 state 管理 (Issue #131) ---
# Twitch / YouTube の state ストアとは分離し、プロバイダ間の state 混同を防ぐ。
_twitcasting_oauth_state_lock = threading.Lock()
_pending_twitcasting_oauth_states = {}  # state -> expires_timestamp


def _purge_expired_twitcasting_oauth_states(now):
    expired = [k for k, exp in _pending_twitcasting_oauth_states.items() if now > exp]
    for k in expired:
        del _pending_twitcasting_oauth_states[k]


def _issue_twitcasting_oauth_state():
    value = secrets.token_urlsafe(32)
    now = time.time()
    with _twitcasting_oauth_state_lock:
        _purge_expired_twitcasting_oauth_states(now)
        while len(_pending_twitcasting_oauth_states) >= _OAUTH_STATE_MAX_ENTRIES:
            oldest_key = min(_pending_twitcasting_oauth_states, key=_pending_twitcasting_oauth_states.get)
            del _pending_twitcasting_oauth_states[oldest_key]
        _pending_twitcasting_oauth_states[value] = now + _OAUTH_STATE_TTL
    return value


def _consume_twitcasting_oauth_state(provided):
    """TwitCasting 用 state を照合し、該当エントリを破棄する（一度だけ有効）。"""
    if not provided or not isinstance(provided, str):
        return False
    now = time.time()
    with _twitcasting_oauth_state_lock:
        _purge_expired_twitcasting_oauth_states(now)
        matched_key = None
        for key in _pending_twitcasting_oauth_states:
            if hmac.compare_digest(provided, key):
                matched_key = key
                break
        if matched_key is None:
            return False
        expires = _pending_twitcasting_oauth_states.pop(matched_key)
        return now <= expires


def _validate_twitcasting_user_id_safe(value):
    if _validate_twitcasting_user_id is not None:
        return _validate_twitcasting_user_id(value)
    if not isinstance(value, str):
        raise ValueError("twitcasting_user_id は文字列で指定してください")
    raw = value.strip()
    if not raw:
        return ""
    if len(raw) > 128 or any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw) or any(bad in raw for bad in ("/", "\\", "?", "#", "..")):
        raise ValueError("twitcasting_user_id が不正です")
    return raw


def _safe_int_config(value, default=0):
    if isinstance(value, bool) or value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _oauth_redirect_uri(host_header, server_port):
    """OAuth の戻り先 URL を、フローを開始したリクエストのホストから組み立てる (Issue #136)。

    Mac の localhost:8080 と iPad の .local:8443 のどちらからでも認可を
    完了できるようにするためのもの。Host は localhost / *.local /
    プライベート IP のみ許可し、それ以外 (外部ホストの差し込み) は
    localhost にフォールバックする。スキームはリクエストを受けた
    リスナーのポートで決める (TLS_PORT = HTTPS)。コールバック側でも
    同じ関数で再構成し、認可開始時とトークン交換時で一致させる。
    """
    host = (host_header or "").strip()
    if host.startswith("["):
        hostname = host[1:].split("]", 1)[0].lower()
    elif ":" in host:
        hostname = host.rsplit(":", 1)[0].lower()
    else:
        hostname = host.lower()
    allowed = hostname in ("localhost", "127.0.0.1", "::1") or hostname.endswith(".local")
    if not allowed and hostname:
        try:
            allowed = ipaddress.ip_address(hostname).is_private
        except ValueError:
            allowed = False
    if not host or not allowed:
        return f"http://localhost:{PORT}/api/twitch/callback"
    scheme = "https" if server_port == TLS_PORT else "http"
    # ホスト名はブラウザが小文字化して送ってくる (URL の仕様でホスト部は
    # 大文字小文字を区別しない) が、Twitch の登録照合は文字列の完全一致の
    # ため、生成側でも小文字に正規化して登録文字列と揃える (Issue #136)。
    return f"{scheme}://{host.lower()}/api/twitch/callback"


# --- トークン保存時のチャンネル一致チェック (Issue #99) ---
# state (Issue #92) は「開始した認可要求への応答か」までしか保証しないため、
# 認可ループを自分で完結させた別アカウントのトークンの保存は止まらない。
# ここでは保存直前にトークンを検証し、broadcaster_id が設定済みで、検証できた
# トークンのユーザーがそれと異なる場合のみ保存を拒否する。
# ・broadcaster_id 未設定（初回設定）なら常に通す
# ・トークン自体が無効な場合は対象外とし、従来の挙動を維持する
# ・検証エンドポイントへ到達できない（ネットワークエラー）場合は
#   ("unreachable") を返し、呼び出し側はフェイルオープン（保存を通し、記録する）
# 検証には対象トークンだけを渡す。保存済みの refresh_token を一緒に渡すと、
# validate 側の 401 自動リフレッシュが旧トークンを更新してしまう副作用があるため。
def _check_token_channel_match(access_token, configured_broadcaster_id):
    """(verdict, token_user_id) を返す。verdict は None / "mismatch" / "unreachable"。"""
    if not configured_broadcaster_id or not access_token:
        return (None, "")
    info = validate_twitch_token({"access_token": access_token})
    if info.get("valid"):
        user_id = str(info.get("user_id") or "")
        if user_id and user_id != str(configured_broadcaster_id):
            return ("mismatch", user_id)
        return (None, user_id)
    if "error" in info:
        return ("unreachable", "")
    return (None, "")


# --- /api/translate のレート制限 (Issue #95) ---
# IP あたり 60回/分の固定ウィンドウ。/api/translate は無認証で外部の翻訳
# エンドポイントを叩くため、LAN 内からの増幅を防ぐ上限として置く。
# 超過分は 429 で返し、クライアント側で翻訳なし表示に劣化させる。
# 正規利用（外国語コメントの翻訳）は毎分数件〜十数件の規模で、当たることは想定しない。
_TRANSLATE_RATE_LIMIT = 60
_translate_rate_lock = threading.Lock()
_translate_rate_windows = {}  # ip -> [ウィンドウ番号, 回数]


def _check_translate_rate(ip):
    window = int(time.time() // 60)
    with _translate_rate_lock:
        entry = _translate_rate_windows.get(ip)
        if entry is None or entry[0] != window:
            _translate_rate_windows[ip] = [window, 1]
            if len(_translate_rate_windows) > 512:
                for stale in [k for k, v in _translate_rate_windows.items() if v[0] != window]:
                    del _translate_rate_windows[stale]
            return True
        if entry[1] >= _TRANSLATE_RATE_LIMIT:
            return False
        entry[1] += 1
        return True


def _parse_multipart_file_upload(content_type, body_bytes):
    """multipart/form-data ボディからアップロードされた (filename, file_bytes) を抽出する。"""
    boundary = None
    for part in content_type.split(";")[1:]:
        part = part.strip()
        if part.lower().startswith("boundary="):
            boundary = part[len("boundary="):].strip()
            if len(boundary) >= 2 and boundary[0] == '"' and boundary[-1] == '"':
                boundary = boundary[1:-1]
            break
    if not boundary:
        raise ValueError("Missing multipart boundary")

    delimiter = b"--" + boundary.encode("latin-1", "ignore")
    chunks = body_bytes.split(delimiter)
    selected = None
    for chunk in chunks[1:]:
        if chunk.startswith(b"--"):
            break
        if chunk.startswith(b"\r\n"):
            chunk = chunk[2:]
        elif chunk.startswith(b"\n"):
            chunk = chunk[1:]
        sep = b"\r\n\r\n"
        sep_idx = chunk.find(sep)
        if sep_idx == -1:
            sep = b"\n\n"
            sep_idx = chunk.find(sep)
            if sep_idx == -1:
                continue
        header_bytes = chunk[:sep_idx]
        payload = chunk[sep_idx + len(sep):]
        if payload.endswith(b"\r\n"):
            payload = payload[:-2]
        elif payload.endswith(b"\n"):
            payload = payload[:-1]

        headers_text = header_bytes.decode("utf-8", "replace")
        disp = ""
        for line in headers_text.splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                if k.strip().lower() == "content-disposition":
                    disp = v.strip()
                    break
        if not disp:
            continue
        field_name = ""
        filename = None
        m_name = re.search(r';\s*name="([^"]*)"', disp)
        if m_name:
            field_name = m_name.group(1)
        m_fn_star = re.search(r";\s*filename\*\s*=\s*(?:UTF-8|utf-8)''([^;\s]+)", disp)
        if m_fn_star:
            filename = urllib.parse.unquote(m_fn_star.group(1))
        else:
            m_fn = re.search(r';\s*filename="((?:\\.|[^"\\])*)"', disp)
            if m_fn:
                filename = m_fn.group(1).replace('\\"', '"').replace("\\\\", "\\")
            else:
                m_fn_bare = re.search(r";\s*filename=([^;\s]+)", disp)
                if m_fn_bare:
                    filename = m_fn_bare.group(1)
        if filename is not None:
            if field_name == "file":
                return filename, payload
            if selected is None:
                selected = (filename, payload)
    if selected is not None:
        return selected
    raise ValueError("No file field found in multipart upload")


# 静的配信を許可するウィジェットディレクトリ（大文字・小文字を区別した完全一致, Issue #52 / SPEC.md §1・§4）
ALLOWED_STATIC_DIRS = frozenset({
    "Admin",
    "AwayAgent",
    "ChatCanvas",
    "Clock",
    "CommentViewer",
    "Controller",
    "EndRoll",
    "KeyboardVisualizer",
    "PngTuber",
    "StampAlert_Twitch",
    "Ticker",
    "VoiceCommand",
    "WebCanvas",
    "shared",
})

# 静的配信で遮断する機密設定ファイル名・禁止拡張子（_is_static_blocked と実パス再検証で共用）
_BLOCKED_STATIC_FILENAMES = frozenset({
    "twitch_config.json",
    "launcher_config.json",
    "avatar_layouts.json",
    "pngtuber_config.json",
    "cubase_bridge_config.json",
    "voice_command_config.json",
    "subtitle_mute_link_state.json",
    "away_mic_mute_state.json",
    "comment_viewer_users.json",
    "stream_prep.json",
    "youtube_api_client_secret.json",
    "youtube_api_state.json",
})
_BLOCKED_STATIC_FILENAME_PREFIXES = tuple(
    f"{name}." for name in sorted(_BLOCKED_STATIC_FILENAMES)
) + ("env-config.local.js.",)
_BLOCKED_STATIC_EXTENSIONS = (
    ".py",
    ".pyc",
    ".command",
    ".sh",
    ".lua",
    ".pem",
    ".key",
    ".jsonl",
    ".corrupt",
    ".tmp",
    ".bak",
    ".migrated",
)

# POST /api/twitch/save-config で Twitch 認証検証・ステータスキャッシュ無効化を起動するキー集合
_TWITCH_CONFIG_VALIDATION_KEYS = frozenset({
    "access_token",
    "refresh_token",
    "client_id",
    "client_secret",
    "broadcaster_id",
    "channel_name",
})


def _is_migrated_segment(segment):
    """移行退避済みファイル・ディレクトリ (.migrated / .migrated-*) を判定する。"""
    lower = segment.lower()
    return lower.endswith(".migrated") or ".migrated-" in lower


def _is_temp_or_corrupt_filename(filename):
    """一時・破損退避・バックアップ退避ファイル (*.tmp.* / *.corrupt.* / *.corrupt-* / *.bak.* / *.bak-*) を判定する。"""
    lower = filename.lower()
    return (
        ".tmp." in lower
        or ".corrupt." in lower
        or ".corrupt-" in lower
        or ".bak." in lower
        or ".bak-" in lower
    )

# OBS Hub WebSocket 配信設定 (Issue #197)
_OBS_HUB_WS_AUTH_TIMEOUT_SEC = 3.0
_OBS_HUB_WS_MAX_MISSED_PONGS = 2
_OBS_HUB_WS_SOCKET_TIMEOUT_SEC = 5.0
_OBS_HUB_WS_FORBIDDEN_QUERY_KEYS = frozenset({"token", "api_token", "widget_token", "access_token"})

# /api/config 応答メトリクス (Issue #197 観測可能性)
_CONFIG_SLOW_THRESHOLD_MS = 1000.0
_CONFIG_METRICS_LOCK = threading.Lock()
_config_request_metrics = {
    "total": 0,
    "errors": 0,
    "slow": 0,
    "last_duration_ms": None,
    "max_duration_ms": 0.0,
    "last_error_at": None,
}


def _record_config_request_metric(duration_ms, *, is_error=False):
    dur = round(max(0.0, float(duration_ms)), 2)
    with _CONFIG_METRICS_LOCK:
        _config_request_metrics["total"] += 1
        _config_request_metrics["last_duration_ms"] = dur
        if dur > _config_request_metrics["max_duration_ms"]:
            _config_request_metrics["max_duration_ms"] = dur
        if dur > _CONFIG_SLOW_THRESHOLD_MS:
            _config_request_metrics["slow"] += 1
        if is_error:
            _config_request_metrics["errors"] += 1
            _config_request_metrics["last_error_at"] = time.time()


def get_config_request_metrics():
    """/api/config の累計・失敗・遅延カウントをスレッドセーフに返す。"""
    with _CONFIG_METRICS_LOCK:
        return {
            "total": _config_request_metrics["total"],
            "errors": _config_request_metrics["errors"],
            "slow": _config_request_metrics["slow"],
            "slow_threshold_ms": _CONFIG_SLOW_THRESHOLD_MS,
            "last_duration_ms": _config_request_metrics["last_duration_ms"],
            "max_duration_ms": _config_request_metrics["max_duration_ms"],
            "last_error_at": _config_request_metrics["last_error_at"],
        }


class UnifiedWidgetHandler(SimpleHTTPRequestHandler):
    # ハンドラのソケットタイムアウト（秒）。Slowloris による 32 スロット枯渇を防ぐ (Issue #52)
    timeout = 15
    # POST ボディの上限 (Issue #86)。正規の API は小さな JSON のみで、1MiB は十分な余裕
    MAX_POST_BODY = 1024 * 1024
    # ボディ読み込みのタイムアウト秒数 (Issue #86)。半開き接続によるスレッド占有を防ぐ
    POST_READ_TIMEOUT = 15

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=BASE_DIR, **kwargs)

    def translate_path(self, path):
        raw_path = path.split("?", 1)[0].split("#", 1)[0]
        unquoted_path = urllib.parse.unquote(raw_path)
        if not self._is_static_request_allowed(unquoted_path):
            return os.path.join(BASE_DIR, "__forbidden_static_path__")
        ext_path = translate_extension_path(path, _EXTENSION_STATIC_MOUNTS)
        if ext_path is not None:
            return ext_path
        return super().translate_path(path)

    def log_message(self, format, *args):
        # OAuth コールバックの認可コード・state や /api/obs/hub/ws クエリに紛れたトークンがログに残らないようマスクする
        if args and isinstance(args[0], str):
            line0 = args[0]
            if "/callback?" in line0:
                line0 = re.sub(
                    r"([^\s?]+/callback)\?[^\s]+",
                    r"\1?<redacted>",
                    line0,
                )
            if "/api/obs/hub/ws?" in line0 and re.search(
                r"(?:^|[?&])(?:token|api_token|widget_token|access_token)=", line0, re.IGNORECASE
            ):
                line0 = re.sub(
                    r"(/api/obs/hub/ws)\?[^\s]+",
                    r"\1?<redacted>",
                    line0,
                )
            if line0 != args[0]:
                args = (line0,) + args[1:]
        # 定期ポーリングやブラウザ自動リクエスト(favicon等)によるターミナルログ出力を抑制
        if len(args) >= 2 and isinstance(args[0], str):
            req_line = args[0]
            status_str = str(args[1])
            if status_str == "101" and "GET /api/obs/hub/ws" in req_line:
                return
            if status_str in ("200", "204"):
                if (
                    "GET /api/subtitle/lang" in req_line
                    or "GET /api/youtube/poll" in req_line
                    or "GET /api/twitcasting/poll" in req_line
                    or "GET /api/launcher/status" in req_line
                    or "GET /api/config" in req_line
                    or "GET /api/pngtuber/level" in req_line
                    or "GET /api/pngtuber/stream" in req_line
                    or "GET /api/chatcanvas/stream" in req_line
                    or "GET /api/obs/hub/stream" in req_line
                    or "GET /api/obs/hub/state" in req_line
                    or "GET /api/tts/status" in req_line
                    or "favicon.ico" in req_line
                    or "apple-touch-icon" in req_line
                    or "onesdk.js" in req_line
                    or ".well-known" in req_line
                ):
                    return
        super().log_message(format, *args)

    def _origin_is_allowed(self, origin):
        """CORS の Access-Control-Allow-Origin を返す対象か判定する (Issue #108 C(3))。

        Origin なし時は ACAO: * を返さず、Origin が存在し同一オリジンのときのみ反射する。
        Origin: null および越境 Origin（sayonari / *.local / LAN IP 等を含む）はすべて反射しない。
        """
        if not origin or origin.lower() == "null":
            return False
        return self._is_same_request_origin(origin)

    def end_headers(self):
        origins = self._all_origins()
        # 単一の同一オリジンのみ Access-Control-Allow-Origin を反射する
        if len(origins) == 1 and self._origin_is_allowed(origins[0]):
            self.send_header("Access-Control-Allow-Origin", origins[0])
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Widget-Token")
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Content-Security-Policy", "frame-ancestors 'self'")
        self.send_header("Referrer-Policy", "no-referrer")
        super().end_headers()

    def do_OPTIONS(self):
        if not self._is_valid_loopback_host():
            self.send_json({"error": "Forbidden"}, 403)
            return
        self.send_response(204)
        self.end_headers()

    def send_json(self, data, status_code=200):
        try:
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            if getattr(self, "close_connection", False):
                self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(json.dumps(data, ensure_ascii=False).encode("utf-8"))
            return True
        except (BrokenPipeError, ConnectionResetError, OSError):
            return False

    def send_html(self, html_text, status_code=200):
        try:
            self.send_response(status_code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(html_text.encode("utf-8"))
        except (BrokenPipeError, ConnectionResetError):
            pass

    # --- API トークン認証・Host/Origin 検証 (Issue #46 / #49) ---
    def _all_origins(self):
        if hasattr(self.headers, "get_all"):
            vals = self.headers.get_all("Origin") or []
        else:
            raw = self.headers.get("Origin")
            vals = [raw] if raw is not None else []
        origins = []
        for v in vals:
            if v is None:
                continue
            for part in str(v).split(","):
                cleaned = part.strip()
                if cleaned:
                    origins.append(cleaned)
        return origins

    def _is_null_origin(self):
        return any(o.lower() == "null" for o in self._all_origins())

    def _is_valid_loopback_host(self):
        """ループバック HTTP リスナーで Host ヘッダを検証する (Issue #49)。

        TLS リスナー (LAN 向け) は対象外。ループバック HTTP リスナーでは
        localhost:<PORT> / 127.0.0.1:<PORT> / [::1]:<PORT> のみ許可し、
        DNS Rebinding 等による別 Host でのアクセスを拒否する。
        """
        if (
            isinstance(getattr(self, "connection", None), ssl.SSLSocket)
            or getattr(self.server, "is_tls_server", False)
        ):
            return True
        raw_host = (self.headers.get("Host") or "").strip().lower()
        port = getattr(self.server, "server_port", None) or PORT
        allowed = {f"localhost:{port}", f"127.0.0.1:{port}", f"[::1]:{port}"}
        if port == 80:
            allowed.update({"localhost", "127.0.0.1", "[::1]"})
        return raw_host in allowed

    def _client_ip(self):
        ip = self.client_address[0] or ""
        # デュアルスタック受けでは IPv4 が ::ffff:a.b.c.d と表れるため正規化する
        if ip.startswith("::ffff:"):
            ip = ip[len("::ffff:"):]
        return ip

    def _client_is_local(self):
        ip = self._client_ip()
        return ip == "::1" or ip.startswith("127.")

    def _has_valid_api_token(self):
        provided = self.headers.get("X-Widget-Token", "")
        if not provided:
            return False
        expected = get_or_create_api_token()
        return bool(expected) and hmac.compare_digest(provided, expected)

    def _is_cross_origin_without_token(self):
        """Origin ヘッダがあり、同一オリジンでなく、有効な API トークンもない越境リクエストか（多値ヘッダ全件検査）。"""
        origins = [o for o in self._all_origins() if o]
        if not origins or self._has_valid_api_token():
            return False
        return any(not self._is_same_request_origin(o) for o in origins)

    def _can_write(self):
        """状態変更・機密取得を許可するか: Origin: null やトークンなし越境 Origin は拒否し、localhost 発信か有効なトークンを所持している場合のみ。"""
        if self._is_null_origin():
            return False
        if self._is_cross_origin_without_token():
            return False
        return self._client_is_local() or self._has_valid_api_token()

    def _is_same_request_origin(self, origin):
        """Origin ヘッダが現在のリクエスト先 (scheme + Host) と同一オリジンかを検証する。"""
        try:
            parsed = urllib.parse.urlparse(origin)
        except Exception:
            return False
        if (
            parsed.scheme not in ("http", "https")
            or parsed.username
            or parsed.password
            or parsed.path not in ("", "/")
            or parsed.params
            or parsed.query
            or parsed.fragment
        ):
            return False
        expected_scheme = (
            "https"
            if (
                isinstance(getattr(self, "connection", None), ssl.SSLSocket)
                or getattr(self.server, "is_tls_server", False)
            )
            else "http"
        )
        if parsed.scheme.lower() != expected_scheme:
            return False
        expected_host = (self.headers.get("Host") or "").strip().lower()
        if not expected_host:
            return False
        return parsed.netloc.lower() == expected_host

    def _require_strict_write_access(self):
        """厳格ガード: _can_write() + 越境 Origin 遮断（YouTube Live / Twitch 操作 API 向け）。"""
        if self._is_null_origin() or self._is_cross_origin_without_token():
            self.send_json({"error": "Forbidden"}, 403)
            return False
        if not self._can_write():
            self.send_json({"error": "unauthorized: API token required"}, 401)
            return False
        return True

    def _require_obs_hub_access(self, *, close_on_reject=False):
        """OBS Hub API 認可境界: localhost または有効 API トークン、不正/多値/null Origin は 403 拒否。"""
        if self._is_null_origin() or self._is_cross_origin_without_token() or not self._can_write():
            if close_on_reject:
                self.close_connection = True
            self.send_json({"error": "Forbidden"}, 403)
            return False
        return True

    def _require_youtube_live_access(self):
        """/api/youtube/live/* 向けの厳格ガード: _can_write() + 越境 Origin 遮断。"""
        return self._require_strict_write_access()

    def _require_local_privileged_post(self):
        """高権限 POST 用の 3 重認可ガード (shutdown / data-migration / updater 共通):

        1. Origin ヘッダ存在時は多値含め全件同一オリジン必須 (403 + close_connection)
        2. localhost 接続必須 (LAN 端末からは有効トークン所持でも 403 + close_connection)
        3. 有効な X-Widget-Token 必須 (401 + close_connection)
        """
        origins = self._all_origins()
        if self._is_null_origin() or any(
            not self._is_same_request_origin(o) for o in origins
        ):
            self.close_connection = True
            self.send_json({"error": "Forbidden"}, 403)
            return False
        if not self._client_is_local():
            self.close_connection = True
            self.send_json({"error": "Forbidden"}, 403)
            return False
        if not self._has_valid_api_token():
            self.close_connection = True
            self.send_json({"error": "unauthorized: API token required"}, 401)
            return False
        return True

    def _require_migration_read_access(self):
        """旧 data/ 候補一覧等の読み取り系ガード: 多値含め越境/null Origin および LAN 未認証を 403 拒否。"""
        origins = self._all_origins()
        if self._is_null_origin() or any(
            not self._is_same_request_origin(o) for o in origins
        ):
            self.close_connection = True
            self.send_json({"error": "Forbidden"}, 403)
            return False
        if not self._can_write():
            self.close_connection = True
            self.send_json({"error": "Forbidden"}, 403)
            return False
        return True

    def _invalidate_caches_after_data_migration(self):
        """旧 data/ 取り込み完了後にインメモリキャッシュと OBS Hub 接続を再同期する。"""
        try:
            from . import config as _cfg_mod
            with _cfg_mod._CONFIG_LOCK:
                _cfg_mod._CONFIG_CACHE["key"] = None
            _cfg_mod._apply_category_preset_overrides()
        except Exception:
            pass
        for mod_name in ("server.pngtuber_audio", "server.voice_command"):
            mod = sys.modules.get(mod_name)
            cache = getattr(mod, "_CONFIG_CACHE", None) if mod is not None else None
            if isinstance(cache, dict):
                cache["key"] = None
        _invalidate_obs_status_cache()
        with _STATUS_VALIDATION_CACHE_LOCK:
            _STATUS_VALIDATION_CACHE["key"] = None
            _STATUS_VALIDATION_CACHE["expires_at"] = 0.0
            _PINNED_AUTH_CACHE["key"] = None
            _PINNED_AUTH_CACHE["expires_at"] = 0.0
        if _OBS_HUB_ENABLED and _request_obs_hub_reconnect is not None:
            try:
                _request_obs_hub_reconnect(reason="data_migration")
            except Exception:
                pass

    def _send_youtube_live_api_error(self, exc):
        if _YouTubeLiveApiError is not None and isinstance(exc, _YouTubeLiveApiError):
            status = exc.status_code if 400 <= exc.status_code <= 599 else 502
            self.send_json({
                "error": exc.message,
                "error_category": exc.category,
                "error_label": exc.label,
                "reason": exc.reason,
            }, status)
            return
        self.send_json({
            "error": "YouTube Live API の呼び出しに失敗しました",
            "error_category": "other",
            "error_label": "その他",
        }, 500)

    def _visible_obs_password(self, config):
        """OBS パスワードは localhost / トークン所持者にのみ返す (Origin: null やそれ以外は空文字)。"""
        if self._is_null_origin() or not self._can_write():
            return ""
        return config.get("obs_password", "") or read_env_local_obs_password()

    def _visible_config_status(self):
        """twitch_config.json の読込状態を返す。LAN 未認証時は最小限 ({status}) に絞る (Issue #148)。"""
        st = get_twitch_config_status()
        if self._can_write():
            return st
        return {"status": st.get("status", "ok")}

    def _send_config_corrupt_error(self):
        """設定ファイル破損による保存抑止を HTTP 409 で返す (Issue #148)。"""
        self.send_json(
            {
                "error": "設定ファイル (twitch_config.json) が破損しているため保存できません。ファイルを修正してから再試行してください。",
                "code": "config_corrupt",
                "config_status": self._visible_config_status(),
            },
            409,
        )

    def _is_static_blocked(self, unquoted_path):
        # 静的ファイルガードの判定 (do_GET の 0-0 / 0-0B と do_HEAD で共用)。
        #   (Issue #173 で certs/・logs/・tools/ ディレクトリ、avatar_layouts.json、.pem/.key/.jsonl 拡張子を追加)
        #   (Issue #185 [6-2] で破損 config 退避ファイル twitch_config.json.corrupt* を追加。
        #    退避ファイルには client_secret 等が平文で含まれるため、twitch_config.json と同じ扱いで遮断する)
        #   隠し判定はファイル名だけでなくパス区画全体で行う（/.git/ や /.gh/ 配下の素通りを防ぐ。.well-known は 0-A の 204 応答のため例外）
        #   先頭区画の判定は /%2fserver/ や /a/../logs/ のような迂回にも効くよう正規化後の区画単位で行う
        normalized_path = posixpath.normpath("/" + unquoted_path.replace("\\", "/").lstrip("/"))
        lower_path = normalized_path.lower()
        basename = lower_path.rsplit("/", 1)[-1]
        path_segments = [seg for seg in lower_path.split("/") if seg]
        if (
            basename in _BLOCKED_STATIC_FILENAMES
            or basename.startswith(_BLOCKED_STATIC_FILENAME_PREFIXES)
            or (path_segments and path_segments[0] in ("server", "server_modules", "certs", "logs", "tools", "data"))
            or lower_path.endswith(_BLOCKED_STATIC_EXTENSIONS)
            or _is_temp_or_corrupt_filename(basename)
            or any(_is_migrated_segment(seg) for seg in path_segments)
            or any(seg.startswith(".") and seg != ".well-known" for seg in path_segments)
        ):
            return True
        # env-config.local.js は OBS パスワードを含むため localhost にのみ配信する (Issue #46)。
        #   LAN のページは /api/config（トークン付き）から取得する経路に一本化する。
        #   script タグはヘッダを付けられないため、判定は localhost かどうかで行う。
        if basename == "env-config.local.js" and not self._client_is_local():
            return True
        return False

    def _is_static_request_allowed(self, unquoted_path):
        """静的配信のホワイトリストと実パスを検証する (Issue #52 / VULN-05)。

        1. URL パス事前検査（制御文字・コロン・各セグメント末尾空白/ドット）
        2. 第1セグメントが ALLOWED_STATIC_DIRS | _EXTENSION_STATIC_MOUNTS に完全一致
        3. realpath + commonpath による symlink 脱出遮断
        4. 相対パス全セグメントと解決後 basename の再検証
        """
        if not unquoted_path:
            return False
        if any(ord(c) < 0x20 or ord(c) == 0x7F for c in unquoted_path):
            return False
        if ":" in unquoted_path:
            return False
        slash_path = unquoted_path.replace("\\", "/")
        for seg in slash_path.split("/"):
            if seg and seg not in (".", "..") and seg.endswith((" ", ".")):
                return False

        normalized_path = posixpath.normpath("/" + slash_path.lstrip("/"))
        segments = [seg for seg in normalized_path.split("/") if seg]
        if not segments:
            return False
        for seg in segments:
            if (
                seg.startswith(".")
                or seg.endswith((" ", "."))
                or ":" in seg
                or _is_migrated_segment(seg)
                or any(ord(c) < 0x20 or ord(c) == 0x7F for c in seg)
            ):
                return False

        first_seg = segments[0]
        if first_seg in _EXTENSION_STATIC_MOUNTS:
            allowed_root = os.path.realpath(_EXTENSION_STATIC_MOUNTS[first_seg])
            fs_path = (
                os.path.join(allowed_root, *segments[1:])
                if len(segments) > 1
                else allowed_root
            )
        elif first_seg in ALLOWED_STATIC_DIRS:
            allowed_root = os.path.realpath(os.path.join(BASE_DIR, first_seg))
            fs_path = (
                os.path.join(allowed_root, *segments[1:])
                if len(segments) > 1
                else allowed_root
            )
        else:
            return False

        try:
            real_target = os.path.realpath(fs_path.rstrip("/"))
            if os.path.commonpath([allowed_root, real_target]) != allowed_root:
                return False
            rel_path = os.path.relpath(real_target, allowed_root)
        except ValueError:
            return False

        rel_segments = [] if rel_path == "." else rel_path.split(os.sep)
        for seg in rel_segments:
            if (
                not seg
                or seg.startswith(".")
                or seg.endswith((" ", "."))
                or ":" in seg
                or _is_migrated_segment(seg)
                or any(ord(c) < 0x20 or ord(c) == 0x7F for c in seg)
            ):
                return False

        if rel_segments:
            real_basename_lower = os.path.basename(real_target).lower()
            if (
                real_basename_lower in _BLOCKED_STATIC_FILENAMES
                or real_basename_lower.startswith(_BLOCKED_STATIC_FILENAME_PREFIXES)
                or real_basename_lower.endswith(_BLOCKED_STATIC_EXTENSIONS)
                or _is_temp_or_corrupt_filename(real_basename_lower)
            ):
                return False
            if real_basename_lower == "env-config.local.js" and not self._client_is_local():
                return False
        return True

    def _maybe_serve_missing_env_local_js(self, unquoted_path, head_only=False):
        """shared/env-config.local.js が未配置（または data/ へ移行済み）のとき、
        localhost からの GET/HEAD に空の JS スタブ (200) を返す (Issue #177)。

        Issue #153 以降、通常運用では shared/env-config.local.js は存在せず
        /api/config から設定を取得する。各 HTML の任意ローカル上書き用
        <script src="../shared/env-config.local.js"> が 404 でコンソールエラーや
        E2E スモーク失敗を起こさないよう、ファイル不在時のみ 200 を返す。
        LAN クライアントは事前に _is_static_blocked() で 403 遮断済み。
        """
        normalized = posixpath.normpath("/" + unquoted_path.replace("\\", "/").lstrip("/"))
        if normalized != "/shared/env-config.local.js":
            return False
        if not self._client_is_local():
            return False
        base_dir = getattr(self, "directory", None) or BASE_DIR
        fs_path = os.path.join(base_dir, "shared", "env-config.local.js")
        if os.path.lexists(fs_path):
            return False
        body = b"// shared/env-config.local.js is optional; settings are loaded via /api/config.\n"
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if not head_only:
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass
        return True

    def do_HEAD(self):
        # SimpleHTTPRequestHandler.do_HEAD は do_GET のガードを通らないため、
        # 同じ静的ガードを適用してから親実装に委ねる (PR #186 レビュー指摘 1)。
        # 遮断時は HEAD の作法どおり本文を返さない。
        if not self._is_valid_loopback_host():
            try:
                self.send_response(403)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", "0")
                self.end_headers()
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        parsed_head = urllib.parse.urlparse(self.path)
        unquoted_path = urllib.parse.unquote(parsed_head.path)
        if unquoted_path == "/admin":
            try:
                self.send_response(302)
                self.send_header("Location", "/admin/")
                self.send_header("Content-Length", "0")
                self.end_headers()
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        if unquoted_path.startswith("/admin/"):
            rewritten = "/Admin/" + unquoted_path[len("/admin/"):]
            self.path = urllib.parse.quote(rewritten, safe="/:@-._~") + (f"?{parsed_head.query}" if parsed_head.query else "")
            unquoted_path = rewritten
        if unquoted_path in ("/pad.html", "/WebCanvas", "/WebCanvas/", "/WebCanvas/pad.html"):
            try:
                self.send_response(302)
                self.send_header("Location", "/ChatCanvas/pad.html?mode=annotate")
                self.send_header("Content-Length", "0")
                self.end_headers()
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        if self._is_static_blocked(unquoted_path) or not self._is_static_request_allowed(unquoted_path):
            try:
                self.send_response(403)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", "0")
                self.end_headers()
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        if self._maybe_serve_missing_env_local_js(unquoted_path, head_only=True):
            return
        super().do_HEAD()

    def list_directory(self, path):
        # ディレクトリ一覧はファイル構成の露出になるため常時 403 とする (Issue #173)。
        # send_head 経由 (GET / HEAD 双方) で呼ばれるため、本文は送らない。
        try:
            self.send_response(403)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", "0")
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError):
            pass
        return None

    def do_GET(self):
        if not self._is_valid_loopback_host():
            self.send_json({"error": "Forbidden"}, 403)
            return

        parsed = urllib.parse.urlparse(self.path)
        query = urllib.parse.parse_qs(parsed.query)
        unquoted_path = urllib.parse.unquote(parsed.path)

        # 旧 /obs-ws トンネルは Phase 3 (Issue #211) で撤去済みのため、HTTP/TLS ともに明示的に 404 を返す
        if unquoted_path == "/obs-ws":
            self.send_json({"error": "Not Found"}, 404)
            return

        # 0-0. セキュリティ保護: 設定ファイル・秘密鍵・ログ・Python ソース等への直接HTTPアクセスを遮断
        #   判定本体は _is_static_blocked() に共通化し、do_HEAD からも同じ判定を使う (PR #186 レビュー指摘 1)
        if self._is_static_blocked(unquoted_path):
            self.send_json({"error": "Forbidden"}, 403)
            return

        # 0-A. ブラウザ・iPad Safari が自動要求するアイコンや DevTools メタデータは 204 で応答して 404 ログを防止
        if (
            unquoted_path in ("/favicon.ico", "/apple-touch-icon.png", "/apple-touch-icon-precomposed.png")
            or unquoted_path.startswith("/.well-known/")
        ):
            self.send_response(204)
            self.end_headers()
            return

        # 0-A2. iPad Safari のブックマーク互換リダイレクト & 統合管理画面ルーティング (Issue #154)
        #   - Private (_CONTROLLER_ENABLED=True): "/" -> "/Controller/" を維持、"/admin/" でも管理画面を提供
        #   - Public (_CONTROLLER_ENABLED=False): "/" -> "/Admin/"（統合管理画面）
        #   - 旧 WebCanvas pad パス ("/pad.html", "/WebCanvas", "/WebCanvas/", "/WebCanvas/pad.html")
        #     -> 統合版 "/ChatCanvas/pad.html?mode=annotate" (Issue #161 オーナー裁定)
        if unquoted_path in (
            "/",
            "/index.html",
            "/Controller",
            "/BGMController.html",
            "/Controller/BGMController.html",
            "/Controller/archive/BGMController.html",
            "/Ticker/controller.html"
        ):
            self.send_response(302)
            self.send_header("Location", "/Controller/" if _CONTROLLER_ENABLED else "/Admin/")
            self.end_headers()
            return

        if unquoted_path == "/admin":
            self.send_response(302)
            self.send_header("Location", "/admin/")
            self.end_headers()
            return

        if unquoted_path.startswith("/admin/"):
            rewritten = "/Admin/" + unquoted_path[len("/admin/"):]
            self.path = urllib.parse.quote(rewritten, safe="/:@-._~") + (f"?{parsed.query}" if parsed.query else "")
            parsed = urllib.parse.urlparse(self.path)
            unquoted_path = rewritten

        if unquoted_path in ("/pad.html", "/WebCanvas", "/WebCanvas/", "/WebCanvas/pad.html"):
            self.send_response(302)
            self.send_header("Location", "/ChatCanvas/pad.html?mode=annotate")
            self.end_headers()
            return

        # 0-B. わんコメ OneSDK (../../preset/__origin/js/onesdk.js) がローカルサーバー経由で呼ばれた場合の 404 防止スタブ
        if unquoted_path.endswith("/onesdk.js"):
            try:
                self.send_response(200)
                self.send_header("Content-Type", "application/javascript; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"/* OneSDK stub: running in standalone server mode */\n")
            except (BrokenPipeError, ConnectionResetError):
                pass
            return

        # 0-C. 旧「Ticker 2」フォルダを参照している OBS ブラウザソースがあった場合、自動で「Ticker」へフォールバック
        if unquoted_path.startswith("/Ticker 2/"):
            rewritten = "/Ticker/" + unquoted_path[len("/Ticker 2/"):]
            self.path = urllib.parse.quote(rewritten, safe="/:@-._~") + (f"?{parsed.query}" if parsed.query else "")
            parsed = urllib.parse.urlparse(self.path)

        # 0-D0. API トークン発行（localhost 限定、Origin: null および越境 Origin は多値含め全件検証で拒否）
        if parsed.path == "/api/auth/token":
            origins = self._all_origins()
            if (
                self._client_is_local()
                and not self._is_null_origin()
                and all(self._is_same_request_origin(o) for o in origins)
            ):
                self.send_json({"api_token": get_or_create_api_token()})
            else:
                self.send_json({"error": "Forbidden"}, 403)
            return

        # 0-D. 軽量ローカル設定取得エンドポイント（外部API通信を行わず数msで即答・初期ロードのフリーズ防止）
        if parsed.path == "/api/config":
            cfg_t0 = time.monotonic()
            cfg_sent_ok = False
            try:
                config = load_twitch_config()
                explicit_enabled = get_explicit_enabled_widgets()
                configured_widgets = detect_configured_widgets(
                    config,
                    explicit_enabled_widgets=explicit_enabled,
                )
                wizard_initial_enabled = resolve_wizard_initial_enabled(
                    configured_widgets,
                    explicit_enabled,
                )
                # Controller 系が無効な構成では LAN 情報を空で返す (Issue #150 PR-3)。
                # クライアント側 (shared/env-config.js) は配列でなければ無視する。
                net_info = get_lan_network_info() if get_lan_network_info is not None else {
                    "lan_ips": [], "local_hostname": ""
                }
                server_port = getattr(self.server, "server_port", None) or PORT
                tc_redirect_uri = (
                    _tc_build_redirect_uri(server_port)
                    if _tc_build_redirect_uri is not None
                    else f"http://localhost:{server_port}/api/twitcasting/callback"
                )
                can_write = self._can_write()
                payload = {
                    "status": "ok",
                    "app_version": APP_VERSION,
                    "install_mode": INSTALL_MODE,
                    "data_dir_mode": DATA_DIR_MODE,
                    "self_update_supported": bool(SELF_UPDATE_SUPPORTED),
                    "self_update_disabled_reason": SELF_UPDATE_DISABLED_REASON,
                    "config_status": self._visible_config_status(),
                    "configured": bool(config.get("client_id") and config.get("access_token")),
                    "channel_name": config.get("channel_name", ""),
                    "youtube_handle": config.get("youtube_handle", "@your_channel"),
                    "youtube_video_id": config.get("youtube_video_id", ""),
                    "twitcasting_configured": bool(config.get("twitcasting_access_token") and config.get("twitcasting_user_id")),
                    "twitcasting_has_client_credentials": bool(config.get("twitcasting_client_id") and config.get("twitcasting_client_secret")),
                    "twitcasting_client_id": config.get("twitcasting_client_id", "") if can_write else "",
                    "twitcasting_has_client_secret": bool(config.get("twitcasting_client_secret")),
                    "twitcasting_has_access_token": bool(config.get("twitcasting_access_token")),
                    "twitcasting_user_id": config.get("twitcasting_user_id", ""),
                    "twitcasting_token_expires_at": _safe_int_config(config.get("twitcasting_token_expires_at"), 0),
                    "broadcaster_id": config.get("broadcaster_id", "") if can_write else "",
                    "client_id": config.get("client_id", "") if can_write else "",
                    "twitch_has_client_secret": bool(config.get("client_secret")),
                    "twitch_has_access_token": bool(config.get("access_token")),
                    "redirect_uris": {
                        "twitch": _oauth_redirect_uri(self.headers.get("Host"), server_port),
                        "twitcasting": tc_redirect_uri,
                        "youtube": _YOUTUBE_REDIRECT_URI,
                    },
                    "server_port": server_port,
                    "obs_password": self._visible_obs_password(config),
                    "obs_password_configured": bool(config.get("obs_password") or read_env_local_obs_password()),
                    "obs_ws_port": config.get("obs_ws_port", OBS_WS_UPSTREAM_PORT),
                    "streamer_name": config.get("streamer_name", ""),
                    "pngtuber_source_name": config.get("pngtuber_source_name", ""),
                    "current_ticker": config.get("current_ticker", ""),
                    "ticker_speed": config.get("ticker_speed", 80),
                    "keyboard_bgm_fade_out_ms": config.get(
                        "keyboard_bgm_fade_out_ms", DEFAULT_KEYBOARD_BGM_FADE_MS
                    ),
                    "keyboard_bgm_fade_in_ms": config.get(
                        "keyboard_bgm_fade_in_ms", DEFAULT_KEYBOARD_BGM_FADE_MS
                    ),
                    "title_templates": config.get("title_templates"),
                    "ticker_presets": config.get("ticker_presets"),
                    "x_share_prefix": config.get("x_share_prefix"),
                    "wizard_completed": bool(config.get("wizard_completed", False)),
                    "enabled_widgets": config.get("enabled_widgets", DEFAULT_ENABLED_WIDGETS),
                    "configured_widgets": configured_widgets,
                    "wizard_initial_enabled": wizard_initial_enabled,
                    "widget_styles": config.get("widget_styles", DEFAULT_WIDGET_STYLES),
                    "controller_enabled": bool(_CONTROLLER_ENABLED),
                    "viewer_settings": config.get("viewer_settings", DEFAULT_COMMENT_VIEWER_SETTINGS),
                    "presets": CATEGORY_PRESETS,
                    "lan_ips": net_info["lan_ips"],
                    "local_hostname": net_info["local_hostname"]
                }
                if self._can_write():
                    env_obs_names = read_env_local_obs_names()
                    for field in ("obs_scene_names", "obs_media_sources", "obs_filter_names", "obs_audio_sources"):
                        raw_env = env_obs_names.get(field) if isinstance(env_obs_names, dict) else None
                        srv_map = config.get(field)
                        if isinstance(srv_map, dict) and srv_map:
                            merged_names = dict(raw_env) if isinstance(raw_env, dict) else {}
                            merged_names.update(srv_map)
                            payload[field] = merged_names
                        elif raw_env is not None:
                            payload[field] = dict(raw_env) if isinstance(raw_env, dict) else raw_env
                        else:
                            payload[field] = {}
                    payload["ticker_scene_map"] = config.get("ticker_scene_map")
                    if not str(payload["pngtuber_source_name"] or "").strip() and isinstance(env_obs_names, dict) and env_obs_names.get("pngtuber_source_name"):
                        payload["pngtuber_source_name"] = env_obs_names["pngtuber_source_name"]
                cfg_sent_ok = bool(self.send_json(payload))
            except Exception:
                self.send_json({"error": "Failed to load configuration"}, 500)
                cfg_sent_ok = False
            finally:
                _record_config_request_metric(
                    (time.monotonic() - cfg_t0) * 1000.0,
                    is_error=not cfg_sent_ok,
                )
            return

        # 0-D2. 旧 data/ 移行候補一覧取得 API (Issue #231 Phase 1):
        #   読み取り専用・無言自動移行なし・秘密値非露出。
        #   多値 Origin 越境/null・LAN 未認証は 403 + close_connection で遮断。
        if parsed.path == "/api/data-migration/candidates":
            if not self._require_migration_read_access():
                return
            if not _DATA_MIGRATION_ENABLED or discover_migration_candidates is None:
                self.send_json({"error": "Not Found"}, 404)
                return
            has_existing = target_has_existing_user_data(DATA_DIR)
            if not self._client_is_local():
                self.send_json({
                    "status": "ok",
                    "local_only": True,
                    "can_import": False,
                    "target_has_existing_data": has_existing,
                    "migration_needed": False,
                    "auto_prompt": False,
                    "candidates": [],
                })
                return
            candidates = discover_migration_candidates(
                base_dir=BASE_DIR,
                target_data_dir=DATA_DIR,
            )
            has_unmigrated = any(not c.get("already_migrated") for c in candidates)
            self.send_json({
                "status": "ok",
                "local_only": False,
                "can_import": not has_existing,
                "target_data_dir": DATA_DIR,
                "target_has_existing_data": has_existing,
                "migration_needed": (not has_existing) and len(candidates) > 0,
                "auto_prompt": (not has_existing) and has_unmigrated,
                "candidates": candidates,
            })
            return

        # 0-D3. 自己アップデーター状態取得・リリース確認 API (Issue #231 Phase 2):
        #   多値 Origin 越境/null・LAN 未認証は 403 + close_connection で遮断。
        if parsed.path == "/api/updater/status":
            if not self._require_migration_read_access():
                return
            if not _UPDATER_ENABLED or get_updater_status is None:
                self.send_json({"error": "Not Found"}, 404)
                return
            if not self._client_is_local():
                self.send_json({
                    "status": "ok",
                    "local_only": True,
                    "current_version": APP_VERSION,
                    "install_mode": INSTALL_MODE,
                    "self_update_supported": False,
                    "self_update_disabled_reason": "local_only",
                    "disabled_message": "自己アップデートはサーバーを実行している PC（localhost）からのみ操作できます。",
                    "busy": False,
                    "can_apply": False,
                    "can_rollback": False,
                    "release": None,
                    "check_error": None,
                    "check_in_progress": False,
                    "last_state": None,
                    "corrupt_state_warning": None,
                    "backups": [],
                })
                return
            check_raw = query.get("check", [""])[0].strip().lower()
            check_flag = check_raw in ("1", "true", "yes")
            async_check_flag = check_raw == "async"
            poll_async_flag = check_raw == "poll"
            refresh_flag = query.get("refresh", [""])[0].strip().lower() in ("1", "true", "yes")
            status_payload = get_updater_status(
                base_dir=BASE_DIR,
                data_dir=DATA_DIR,
                check_remote=bool(check_flag and SELF_UPDATE_SUPPORTED),
                async_check=bool(async_check_flag and SELF_UPDATE_SUPPORTED),
                poll_async=bool(poll_async_flag and SELF_UPDATE_SUPPORTED),
                force_refresh=refresh_flag,
            )
            self.send_json(status_payload)
            return

        # 1. サーバーおよびTwitchステータス確認
        if parsed.path in ("/api/status", "/api/twitch/status"):
            config = load_twitch_config()
            configured = bool(config.get("client_id") and config.get("access_token"))
            can_write = self._can_write()
            force_refresh = can_write and query.get("refresh", [""])[0].strip().lower() in ("1", "true", "yes")
            channel_info = None
            broadcaster_id = config.get("broadcaster_id", "")
            if configured:
                cache_key = (
                    config.get("access_token", ""),
                    config.get("client_id", ""),
                    broadcaster_id,
                    config.get("channel_name", ""),
                )
                now = time.monotonic()
                cached_hit = None
                if not force_refresh:
                    with _STATUS_VALIDATION_CACHE_LOCK:
                        if (
                            _STATUS_VALIDATION_CACHE["key"] == cache_key
                            and now < _STATUS_VALIDATION_CACHE["expires_at"]
                            and _STATUS_VALIDATION_CACHE["token_info"] is not None
                        ):
                            cached_hit = (
                                copy.deepcopy(_STATUS_VALIDATION_CACHE["token_info"]),
                                copy.deepcopy(_STATUS_VALIDATION_CACHE["channel_info"]),
                                _STATUS_VALIDATION_CACHE["broadcaster_id"],
                            )
                if cached_hit is not None:
                    token_info, channel_info, broadcaster_id = cached_hit
                else:
                    token_info = validate_twitch_token(config)
                    if token_info.get("valid"):
                        # validate_twitch_token 内で自動リフレッシュされた場合に最新トークンを取り込む
                        config = load_twitch_config()
                        b_id = config.get("broadcaster_id", "")
                        if not b_id and token_info.get("user_id"):
                            b_id = token_info["user_id"]
                            config["broadcaster_id"] = b_id
                            save_twitch_config({"broadcaster_id": b_id})
                        elif not b_id and config.get("channel_name"):
                            b_id = get_broadcaster_id_by_login(config["channel_name"], config)
                            if b_id:
                                config["broadcaster_id"] = b_id
                                save_twitch_config({"broadcaster_id": b_id})
                        broadcaster_id = b_id
                        if b_id:
                            c_data, c_code = twitch_request(f"channels?broadcaster_id={b_id}", "GET", config=config)
                            if c_code == 200 and c_data.get("data"):
                                channel_info = c_data["data"][0]
                    with _STATUS_VALIDATION_CACHE_LOCK:
                        _STATUS_VALIDATION_CACHE["key"] = cache_key
                        _STATUS_VALIDATION_CACHE["expires_at"] = time.monotonic() + _STATUS_VALIDATION_CACHE_TTL_SEC
                        _STATUS_VALIDATION_CACHE["token_info"] = copy.deepcopy(token_info)
                        _STATUS_VALIDATION_CACHE["channel_info"] = copy.deepcopy(channel_info)
                        _STATUS_VALIDATION_CACHE["broadcaster_id"] = broadcaster_id
            else:
                token_info = {
                    "valid": False, "scopes": [], "missing_scopes": REQUIRED_SCOPES
                }

            tls_info = getattr(_server_config, "SSL_CONTEXT_INFO", {}) or {}
            tls_store_ok = bool(tls_info.get("ok"))
            if can_write:
                resp_token_info = token_info
                resp_channel_info = channel_info
                resp_broadcaster_id = broadcaster_id
                resp_client_id = config.get("client_id", "")
                resp_tls_store = {
                    "ok": tls_store_ok,
                    "ca_count": int(tls_info.get("ca_count", 0)),
                    "source": str(tls_info.get("source", "none")),
                    "error": tls_info.get("error"),
                }
            else:
                resp_token_info = {"valid": bool(token_info.get("valid"))}
                resp_channel_info = None
                resp_broadcaster_id = ""
                resp_client_id = ""
                resp_tls_store = {
                    "ok": tls_store_ok,
                }

            self.send_json({
                "status": "ok",
                "config_status": self._visible_config_status(),
                "configured": configured,
                "tls_store_ok": tls_store_ok,
                "tls_store": resp_tls_store,
                "presets": CATEGORY_PRESETS,
                "channel_info": resp_channel_info,
                "channel_name": config.get("channel_name", ""),
                "youtube_handle": config.get("youtube_handle", "@your_channel"),
                "youtube_video_id": config.get("youtube_video_id", ""),
                "broadcaster_id": resp_broadcaster_id,
                "client_id": resp_client_id,
                "obs_password": self._visible_obs_password(config),
                "current_ticker": config.get("current_ticker", ""),
                "ticker_speed": config.get("ticker_speed", 80),
                "title_templates": config.get("title_templates"),
                "ticker_presets": config.get("ticker_presets"),
                "x_share_prefix": config.get("x_share_prefix"),
                "viewer_settings": config.get("viewer_settings", DEFAULT_COMMENT_VIEWER_SETTINGS),
                "token_info": resp_token_info,
                "required_scopes": REQUIRED_SCOPES
            })
            return

        # 1-B. Twitch カテゴリ検索プロキシ (Issue #95)
        if parsed.path == "/api/twitch/categories":
            if not self._require_strict_write_access():
                return
            raw_query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            q_list = raw_query.get("q")
            if not q_list:
                self.send_json({"error": "検索キーワード (q) を指定してください。"}, 400)
                return
            if len(q_list) > 1:
                self.send_json({"error": "検索キーワード (q) は 1 つだけ指定してください。"}, 400)
                return
            raw_q = q_list[0]
            if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw_q):
                self.send_json({"error": "検索キーワード (q) が不正です。"}, 400)
                return
            q = raw_q.strip()
            if not q:
                self.send_json({"error": "検索キーワード (q) を指定してください。"}, 400)
                return
            if len(q) > 100:
                self.send_json({"error": "検索キーワード (q) が不正です。"}, 400)
                return
            first = 20
            first_list = raw_query.get("first")
            if first_list is not None:
                if len(first_list) > 1:
                    self.send_json({"error": "first は 1 つだけ指定してください。"}, 400)
                    return
                raw_first = first_list[0].strip()
                if not (raw_first.isascii() and raw_first.isdigit()):
                    self.send_json({"error": "first は 1〜50 の整数で指定してください。"}, 400)
                    return
                first = int(raw_first)
                if first < 1 or first > 50:
                    self.send_json({"error": "first は 1〜50 の整数で指定してください。"}, 400)
                    return
            res_data, code = search_twitch_categories(q, first=first)
            self.send_json(res_data, code)
            return

        # 1-C. Twitch ユーザーアバター解決プロキシ (Issue #106)
        if parsed.path == "/api/twitch/avatar":
            if not self._require_strict_write_access():
                return
            raw_query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            login_list = raw_query.get("login")
            if not login_list:
                self.send_json({"error": "login を指定してください。"}, 400)
                return
            if len(login_list) > 1:
                self.send_json({"error": "login は 1 つだけ指定してください。"}, 400)
                return
            res_data, code = resolve_twitch_user_avatar(login_list[0])
            self.send_json(res_data, code)
            return

        # 2. Twitch OAuth ワンクリック認可開始エンドポイント
        if parsed.path == "/api/twitch/auth":
            config = load_twitch_config()
            client_id = (query.get("client_id", [""])[0] or config.get("client_id", "")).strip()
            if not client_id:
                self.send_html(f"""
                <html><body style="background:#111216;color:#fff;font-family:sans-serif;padding:24px;">
                <h3>⚠️ Client ID が未設定です</h3>
                <p>先に {_settings_guide()}で Client ID を入力・保存してください。</p>
                </body></html>
                """, 400)
                return

            redirect_uri = _oauth_redirect_uri(self.headers.get("Host"), self.server.server_port)
            response_type = "code" if config.get("client_secret", "").strip() else "token"
            scope_str = " ".join(REQUIRED_SCOPES + OPTIONAL_PINNED_COMMENT_SCOPES)
            auth_params = urllib.parse.urlencode({
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "response_type": response_type,
                "scope": scope_str,
                "force_verify": "true",
                "state": _issue_oauth_state()
            })
            auth_url = f"https://id.twitch.tv/oauth2/authorize?{auth_params}"
            self.send_response(302)
            self.send_header("Location", auth_url)
            self.end_headers()
            return

        # 3. Twitch OAuth コールバック（Codeフロー ＆ Implicit フロー両対応）
        if parsed.path == "/api/twitch/callback":
            code = query.get("code", [""])[0]
            if code:
                # OAuth state の照合 (Issue #92)。一致しなければトークン交換に進まない
                if not _consume_oauth_state(query.get("state", [""])[0]):
                    self.send_html(f"""
                    <html><body style="background:#111216;color:#f87171;font-family:sans-serif;padding:24px;">
                    <h3>⚠️ 認可の検証に失敗しました</h3>
                    <p style="color:#cbd5e1;">認可フローの state が一致しませんでした。{_oauth_retry_guide_prefix()}認可を最初からやり直してください。</p>
                    </body></html>
                    """, 400)
                    return
                config = load_twitch_config()
                client_id = config.get("client_id", "").strip()
                client_secret = config.get("client_secret", "").strip()
                redirect_uri = _oauth_redirect_uri(self.headers.get("Host"), self.server.server_port)
                token_params = urllib.parse.urlencode({
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "code": code,
                    "grant_type": "authorization_code",
                    "redirect_uri": redirect_uri
                }).encode("utf-8")
                try:
                    req = urllib.request.Request("https://id.twitch.tv/oauth2/token", data=token_params, method="POST")
                    with urllib.request.urlopen(req, context=SSL_CONTEXT, timeout=10) as resp:
                        t_data = json.loads(resp.read().decode("utf-8"))
                        # チャンネル一致チェック (Issue #99): 設定済み broadcaster と
                        # 異なるユーザーのトークンは保存しない
                        verdict, token_user_id = _check_token_channel_match(
                            t_data.get("access_token", ""), config.get("broadcaster_id"))
                        if verdict == "mismatch":
                            log_event("twitch-token.channel-mismatch", {
                                "source": "oauth_callback",
                                "configured_broadcaster_id": str(config.get("broadcaster_id")),
                                "token_user_id": token_user_id,
                            })
                            self.send_html(f"""
                            <html><body style="background:#111216;color:#f87171;font-family:sans-serif;padding:24px;">
                            <h3>⚠️ トークンの保存を中止しました</h3>
                            <p style="color:#cbd5e1;">認可された Twitch アカウントが、設定済みのチャンネルと一致しません。設定済みのチャンネルと同じアカウントでログインし、{_oauth_retry_guide_prefix()}認可をやり直してください。</p>
                            </body></html>
                            """, 403)
                            return
                        if verdict == "unreachable":
                            log_event("twitch-token.channel-check-skipped", {
                                "source": "oauth_callback",
                                "reason": "validation_unreachable",
                            })
                        save_twitch_config({
                            "access_token": t_data.get("access_token", ""),
                            "refresh_token": t_data.get("refresh_token", "")
                        }, raise_on_error=True)
                        _invalidate_twitch_status_cache()
                        self.send_html("""
                        <html><body style="background:#111216;color:#10b981;font-family:sans-serif;padding:32px;text-align:center;">
                        <h2>✅ Twitch 全スコープ認可＆トークン保存が完了しました！</h2>
                        <p style="color:#cbd5e1;">このタブを閉じて、統合管理画面（<code>/admin/#integrations</code>）に戻ってください。</p>
                        <script>
                          try {
                            const bc = new BroadcastChannel('obs_widgets_twitch_auth_v1');
                            bc.postMessage({ type: 'auth_updated', timestamp: Date.now() });
                          } catch (e) {}
                          setTimeout(()=>window.close(), 1500);
                        </script>
                        </body></html>
                        """)
                        return
                except Exception as e:
                    self.send_html(f"<html><body style='background:#111;color:#f87171;padding:24px;'><h3>認可エラー: {html.escape(str(e))}</h3></body></html>", 500)
                    return

            self.send_html("""
            <!DOCTYPE html>
            <html lang="ja">
            <head><meta charset="UTF-8"><title>Twitch 認証完了処理中...</title></head>
            <body style="background:#111216;color:#efeff1;font-family:sans-serif;padding:32px;text-align:center;">
              <h2 id="msg">🔄 トークンを保存しています...</h2>
              <p id="sub" style="color:#8c909c;font-size:14px;"></p>
              <script>
                (async () => {
                  const hash = window.location.hash.substring(1);
                  const params = new URLSearchParams(hash);
                  const token = params.get('access_token');
                  const oauthState = params.get('state');
                  if (!token) {
                    document.getElementById('msg').textContent = '⚠️ トークンが見つかりませんでした';
                    document.getElementById('sub').textContent = 'このページのアドレス (/api/twitch/callback まで) が、Twitch開発者コンソールの OAuth Redirect URLs に登録されているか確認してください。';
                    return;
                  }
                  const res = await fetch('/api/twitch/save-config', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({ access_token: token, oauth_state: oauthState })
                  });
                  if (res.ok) {
                    document.getElementById('msg').style.color = '#10b981';
                    document.getElementById('msg').textContent = '✅ Twitch 全スコープ認可が完了しました！';
                    document.getElementById('sub').textContent = '自動的にウィンドウを閉じます...';
                    try {
                      const bc = new BroadcastChannel('obs_widgets_twitch_auth_v1');
                      bc.postMessage({ type: 'auth_updated', timestamp: Date.now() });
                    } catch (e) {}
                    setTimeout(() => window.close(), 1200);
                  } else {
                    document.getElementById('msg').textContent = '❌ 保存に失敗しました';
                  }
                })();
              </script>
            </body>
            </html>
            """)
            return

        # 4. VOICEVOX ステータス＆話者一覧取得
        if parsed.path in ("/api/voicevox/status", "/api/voicevox/speakers"):
            data, code = fetch_voicevox_speakers()
            self.send_json(data, code)
            return

        # 5. 音声認識字幕ちゃん連動：現在の翻訳言語ステータス取得 (ハートビート自動記録)
        if parsed.path == "/api/subtitle/lang":
            if not _SUBTITLE_LANG_ENABLED or get_current_subtitle_lang_status is None:
                self.send_json({"error": "subtitle_lang is not available"}, 404)
                return
            if record_heartbeat is not None:
                record_heartbeat("jimakuchan")
            self.send_json(get_current_subtitle_lang_status())
            return

        # 5-A. アバター配置の共有データ取得 (Issue #170)
        if parsed.path == "/api/avatar-layouts":
            if not _AVATAR_LAYOUTS_ENABLED:
                self.send_json({"error": "avatar layouts are not available"}, 404)
                return
            self.send_json(_load_avatar_layouts())
            return

        # 5-A2. feed ログのセッション状態取得 (Issue #179 / Issue #83)。
        #       配信中に CommentViewer がリロードされても、クライアントが
        #       記録状態を復元できるようサーバー側の状態を返す。
        if parsed.path == "/api/feed-log/status":
            self.send_json({
                "session_open": feed_log_session_open(),
                "record_off_stream_comments": feed_log_off_stream_comments_enabled(),
            })
            return

        # 5-B. クライアント死活監視ハートビートエンドポイント
        #     obs=1/0 が付いている場合は、そのクライアントの OBS WebSocket 接続状態も記録する
        if parsed.path == "/api/heartbeat":
            if record_heartbeat is None:
                # Controller 系が無効な構成ではハートビート受け口を持たない (Issue #150 PR-3)
                self.send_json({"error": "Not Found"}, 404)
                return
            client_name = (query.get("client", [""])[0] or "").strip().lower()
            obs_raw = (query.get("obs", [""])[0] or "").strip()
            obs_connected = {"1": True, "0": False}.get(obs_raw)
            if client_name:
                record_heartbeat(client_name, obs_connected)
            self.send_json({"status": "ok", "client": client_name})
            return

        # 6. YouTube Live チャット＆アラート取得ポーリング
        if parsed.path == "/api/youtube/poll":
            try:
                since_seq = int(query.get("since", ["0"])[0])
            except Exception:
                since_seq = 0
            config = load_twitch_config()
            res = YOUTUBE_MANAGER.touch_client_poll(since_seq)
            res["youtube_handle"] = config.get("youtube_handle", "@your_channel")
            res["youtube_video_id"] = config.get("youtube_video_id", "")
            self.send_json(res)
            return

        # 6-A. Google OAuth 2.0 認可開始 (YouTube 枠作成 API 用、Mac localhost 専用)
        if parsed.path == "/api/youtube/auth":
            if not _YOUTUBE_LIVE_API_ENABLED or _yt_build_authorization_url is None:
                self.send_json({"error": "Not Found"}, 404)
                return
            if self._is_null_origin() or not self._client_is_local():
                self.send_html("""
                <html><body style="background:#111216;color:#f87171;font-family:sans-serif;padding:24px;">
                <h3>⚠️ ローカルブラウザ専用です</h3>
                <p style="color:#cbd5e1;">YouTube の Google 認可はサーバーを動かしている PC 上のブラウザ（<code>http://localhost:8080/admin/#integrations</code>）から実行してください。</p>
                </body></html>
                """, 403)
                return
            secret_info = _yt_inspect_client_secret() if _yt_inspect_client_secret is not None else {"configured": False}
            if not secret_info.get("configured"):
                msg = html.escape(secret_info.get("error") or "youtube_api_client_secret.json が未設定または不正です")
                self.send_html(f"""
                <html><body style="background:#111216;color:#f87171;font-family:sans-serif;padding:24px;">
                <h3>⚠️ クライアント設定が見つかりません</h3>
                <p style="color:#cbd5e1;">{msg}</p>
                <p style="color:#94a3b8;">統合管理画面（<code>/admin/#integrations</code>）からクライアント JSON（<code>youtube_api_client_secret.json</code>）または Client ID / Secret を保存してからやり直してください。</p>
                </body></html>
                """, 400)
                return
            state = _issue_youtube_oauth_state()
            try:
                auth_url = _yt_build_authorization_url(state)
            except Exception as exc:
                _consume_youtube_oauth_state(state)
                msg = html.escape(getattr(exc, "message", str(exc)))
                self.send_html(f"""
                <html><body style="background:#111216;color:#f87171;font-family:sans-serif;padding:24px;">
                <h3>⚠️ クライアント設定が見つかりません</h3>
                <p style="color:#cbd5e1;">{msg}</p>
                <p style="color:#94a3b8;">統合管理画面（<code>/admin/#integrations</code>）からクライアント JSON（<code>youtube_api_client_secret.json</code>）または Client ID / Secret を保存してからやり直してください。</p>
                </body></html>
                """, 400)
                return
            self.send_response(302)
            self.send_header("Location", auth_url)
            self.end_headers()
            return

        # 6-B. Google OAuth 2.0 コールバック
        if parsed.path == "/api/youtube/callback":
            if not _YOUTUBE_LIVE_API_ENABLED or _yt_exchange_authorization_code is None:
                self.send_json({"error": "Not Found"}, 404)
                return
            if self._is_null_origin() or not self._client_is_local():
                self.send_html("""
                <html><body style="background:#111216;color:#f87171;font-family:sans-serif;padding:24px;">
                <h3>⚠️ アクセスが拒否されました</h3>
                <p style="color:#cbd5e1;">YouTube の Google 認可コールバックは localhost からのみ受け付けます。</p>
                </body></html>
                """, 403)
                return
            state_param = query.get("state", [""])[0]
            error_param = (query.get("error", [""])[0] or "").strip()
            if error_param:
                _consume_youtube_oauth_state(state_param)
                safe_err = html.escape(error_param)
                self.send_html(f"""
                <html><body style="background:#111216;color:#f87171;font-family:sans-serif;padding:24px;">
                <h3>⚠️ Google 認可がキャンセルまたは拒否されました</h3>
                <p style="color:#cbd5e1;">理由: <code>{safe_err}</code></p>
                </body></html>
                """, 400)
                return
            code = (query.get("code", [""])[0] or "").strip()
            if not _consume_youtube_oauth_state(state_param):
                self.send_html("""
                <html><body style="background:#111216;color:#f87171;font-family:sans-serif;padding:24px;">
                <h3>⚠️ 認可の検証に失敗しました</h3>
                <p style="color:#cbd5e1;">認可フローの state が一致しないか有効期限切れです。統合管理画面（<code>/admin/#integrations</code>）からやり直してください。</p>
                </body></html>
                """, 400)
                return
            if not code:
                self.send_html("""
                <html><body style="background:#111216;color:#f87171;font-family:sans-serif;padding:24px;">
                <h3>⚠️ 認可コードがありません</h3>
                <p style="color:#cbd5e1;">Google からの応答に code パラメータが含まれていません。やり直してください。</p>
                </body></html>
                """, 400)
                return
            try:
                status_info = _yt_exchange_authorization_code(
                    code,
                    configured_youtube_handle=load_twitch_config().get("youtube_handle", ""),
                )
            except Exception as exc:
                safe_msg = html.escape(getattr(exc, "message", "認可トークンの交換に失敗しました"))
                http_code = getattr(exc, "status_code", 500)
                if http_code < 400 or http_code >= 600:
                    http_code = 500
                self.send_html(f"""
                <html><body style="background:#111216;color:#f87171;font-family:sans-serif;padding:24px;">
                <h3>⚠️ Google 認可を完了できませんでした</h3>
                <p style="color:#cbd5e1;">{safe_msg}</p>
                </body></html>
                """, http_code)
                return
            safe_ch = html.escape(status_info.get("channel_title") or status_info.get("channel_id") or "")
            self.send_html(f"""
            <html><body style="background:#111216;color:#10b981;font-family:sans-serif;padding:32px;text-align:center;">
            <h2>✅ YouTube 枠作成用 Google 認可が完了しました！</h2>
            <p style="color:#cbd5e1;">認可チャンネル: <strong>{safe_ch}</strong></p>
            <p style="color:#94a3b8;">このタブを閉じて統合管理画面（<code>/admin/#integrations</code>）に戻ってください。</p>
            <script>
              try {{
                const bc = new BroadcastChannel('obs_widgets_youtube_auth_v1');
                bc.postMessage({{ type: 'auth_updated', timestamp: Date.now() }});
              }} catch (e) {{}}
              setTimeout(() => window.close(), 1500);
            </script>
            </body></html>
            """)
            return

        # 6-C. YouTube 枠作成 API ステータス取得・既存ストリーム一覧取得（秘密情報は含めない、Origin + _can_write 保護）
        if parsed.path == "/api/youtube/live/status":
            if not _YOUTUBE_LIVE_API_ENABLED or _get_youtube_live_status is None:
                self.send_json({"error": "Not Found"}, 404)
                return
            if not self._require_youtube_live_access():
                return
            self.send_json(_get_youtube_live_status())
            return

        if parsed.path == "/api/youtube/live/streams":
            if not _YOUTUBE_LIVE_API_ENABLED or _yt_list_channel_streams is None:
                self.send_json({"error": "Not Found"}, 404)
                return
            if not self._require_youtube_live_access():
                return
            try:
                streams = _yt_list_channel_streams()
                self.send_json({
                    "status": "ok",
                    "streams": streams,
                    "live_status": _get_youtube_live_status(),
                })
            except Exception as exc:
                self._send_youtube_live_api_error(exc)
            return

        # 6-C2. 配信準備補助ボード 状態取得 API (Issue #191 Phase 1/2, 厳格ガード)
        if parsed.path == "/api/stream-prep/state":
            if not _STREAM_PREP_ENABLED or _get_stream_prep_state is None:
                self.send_json({"error": "Not Found"}, 404)
                return
            if not self._require_strict_write_access():
                return
            try:
                self.send_json(_get_stream_prep_state())
            except Exception as exc:
                print(f"[handler] /api/stream-prep/state failed: {exc}", file=sys.stderr)
                self.send_json({"error": "配信準備ボードの状態取得に失敗しました。"}, 500)
            return

        if parsed.path == "/api/stream-prep/pinned-comment/auth-status":
            if not _STREAM_PREP_ENABLED:
                self.send_json({"error": "Not Found"}, 404)
                return
            if not self._require_strict_write_access():
                return
            try:
                force_refresh = query.get("refresh", [""])[0].strip().lower() in ("1", "true", "yes")
                self.send_json(_get_twitch_pinned_auth_status(force_refresh=force_refresh))
            except Exception as exc:
                print(f"[handler] /api/stream-prep/pinned-comment/auth-status failed: {exc}", file=sys.stderr)
                self.send_json({"error": "固定コメント権限状態の確認に失敗しました。"}, 500)
            return

        if parsed.path == "/api/stream-prep/diagnostics":
            if not _STREAM_PREP_ENABLED or _get_stream_prep_diagnostics is None:
                self.send_json({"error": "Not Found"}, 404)
                return
            if not self._require_strict_write_access():
                return
            try:
                self.send_json(_get_stream_prep_diagnostics())
            except Exception as exc:
                print(f"[handler] /api/stream-prep/diagnostics failed: {exc}", file=sys.stderr)
                self.send_json({"error": "診断ログの取得に失敗しました。"}, 500)
            return

        # 6-D. ツイキャス（TwitCasting）コメントポーリング＆ OAuth 2.0 認可 (Issue #131)
        if parsed.path == "/api/twitcasting/poll":
            if not _TWITCASTING_ENABLED or _TWITCASTING_MANAGER is None:
                self.send_json({"error": "Not Found"}, 404)
                return
            try:
                since_seq = int(query.get("since", ["0"])[0])
            except Exception:
                since_seq = 0
            res = _TWITCASTING_MANAGER.touch_client_poll(since_seq)
            res = dict(res)
            res["config_status"] = self._visible_config_status()
            self.send_json(res)
            return

        if parsed.path == "/api/twitcasting/auth":
            if not _TWITCASTING_ENABLED or _tc_build_authorization_url is None:
                self.send_json({"error": "Not Found"}, 404)
                return
            if self._is_null_origin() or not self._client_is_local():
                self.send_html("""
                <html><body style="background:#111216;color:#f87171;font-family:sans-serif;padding:24px;">
                <h3>⚠️ ローカルブラウザ専用です</h3>
                <p style="color:#cbd5e1;">ツイキャスの認可はサーバーを動かしている PC 上のブラウザ（<code>http://localhost:8080/admin/#integrations</code>）から実行してください。</p>
                </body></html>
                """, 403)
                return
            config = load_twitch_config()
            config_status = get_twitch_config_status()
            client_id = str(config.get("twitcasting_client_id") or "").strip()
            client_secret = str(config.get("twitcasting_client_secret") or "").strip()
            if not client_id or not client_secret:
                if config_status.get("status") == "corrupt":
                    self.send_html("""
                <html><body style="background:#111216;color:#f87171;font-family:sans-serif;padding:24px;">
                <h3>⚠️ 設定ファイル (twitch_config.json) を読み込めませんでした</h3>
                <p style="color:#cbd5e1;"><code>twitch_config.json</code> の引用符（全角・スマートクォート）や JSON 書式を確認・修正してからやり直してください。</p>
                </body></html>
                """, 400)
                else:
                    self.send_html("""
                <html><body style="background:#111216;color:#f87171;font-family:sans-serif;padding:24px;">
                <h3>⚠️ ツイキャスの Client ID / Client Secret が未設定です</h3>
                <p style="color:#cbd5e1;">統合管理画面（<code>/admin/#integrations</code>）で <code>twitcasting_client_id</code> と <code>twitcasting_client_secret</code> を保存してからやり直してください。</p>
                </body></html>
                """, 400)
                return
            state = _issue_twitcasting_oauth_state()
            auth_url = _tc_build_authorization_url(client_id, state)
            self.send_response(302)
            self.send_header("Location", auth_url)
            self.end_headers()
            return

        if parsed.path == "/api/twitcasting/callback":
            if not _TWITCASTING_ENABLED or _tc_exchange_code is None or _tc_build_redirect_uri is None:
                self.send_json({"error": "Not Found"}, 404)
                return
            if self._is_null_origin() or not self._client_is_local():
                self.send_html("""
                <html><body style="background:#111216;color:#f87171;font-family:sans-serif;padding:24px;">
                <h3>⚠️ アクセスが拒否されました</h3>
                <p style="color:#cbd5e1;">ツイキャスの認可コールバックは localhost からのみ受け付けます。</p>
                </body></html>
                """, 403)
                return
            result_param = (query.get("result", [""])[0] or "").strip().lower()
            if result_param == "denied":
                # キャンセル時は state を消費せず 400 を返す
                self.send_html("""
                <html><body style="background:#111216;color:#f87171;font-family:sans-serif;padding:24px;">
                <h3>⚠️ ツイキャス認可がキャンセルされました</h3>
                <p style="color:#cbd5e1;">トークンは保存されていません。必要に応じて管理ページから再度認可を行ってください。</p>
                </body></html>
                """, 400)
                return
            state_param = query.get("state", [""])[0]
            code = (query.get("code", [""])[0] or "").strip()
            if not _consume_twitcasting_oauth_state(state_param):
                self.send_html("""
                <html><body style="background:#111216;color:#f87171;font-family:sans-serif;padding:24px;">
                <h3>⚠️ 認可の検証に失敗しました</h3>
                <p style="color:#cbd5e1;">認可フローの state が一致しないか有効期限切れです。統合管理画面（<code>/admin/#integrations</code>）からやり直してください。</p>
                </body></html>
                """, 400)
                return
            if not code:
                self.send_html("""
                <html><body style="background:#111216;color:#f87171;font-family:sans-serif;padding:24px;">
                <h3>⚠️ 認可コードがありません</h3>
                <p style="color:#cbd5e1;">ツイキャスからの応答に code パラメータが含まれていません。やり直してください。</p>
                </body></html>
                """, 400)
                return
            config = load_twitch_config()
            client_id = str(config.get("twitcasting_client_id") or "").strip()
            client_secret = str(config.get("twitcasting_client_secret") or "").strip()
            if not client_id or not client_secret:
                self.send_html("""
                <html><body style="background:#111216;color:#f87171;font-family:sans-serif;padding:24px;">
                <h3>⚠️ ツイキャスの Client ID / Client Secret が未設定です</h3>
                <p style="color:#cbd5e1;">統合管理画面（<code>/admin/#integrations</code>）で設定を確認してください。</p>
                </body></html>
                """, 400)
                return
            server_port = getattr(self.server, "server_port", None) or PORT
            redirect_uri = _tc_build_redirect_uri(server_port)
            try:
                token_data = _tc_exchange_code(code, client_id, client_secret, redirect_uri)
            except Exception as exc:
                safe_msg = html.escape(getattr(exc, "message", str(exc)))
                http_code = getattr(exc, "status_code", 500)
                if not isinstance(http_code, int) or http_code < 400 or http_code >= 600:
                    http_code = 500
                self.send_html(f"""
                <html><body style="background:#111216;color:#f87171;font-family:sans-serif;padding:24px;">
                <h3>⚠️ ツイキャス認可を完了できませんでした</h3>
                <p style="color:#cbd5e1;">{safe_msg}</p>
                </body></html>
                """, http_code)
                return

            access_token = token_data["access_token"]
            expires_at = int(time.time()) + int(token_data["expires_in"])
            save_payload = {
                "twitcasting_access_token": access_token,
                "twitcasting_token_expires_at": expires_at,
            }
            verified_screen_id = ""
            verified_name = ""
            if _tc_verify_credentials is not None:
                try:
                    verify_data = _tc_verify_credentials(access_token)
                    user_obj = verify_data.get("user") if isinstance(verify_data.get("user"), dict) else {}
                    verified_screen_id = str(user_obj.get("screen_id") or "").strip()
                    verified_name = str(user_obj.get("name") or "").strip()
                except Exception:
                    pass
            if verified_screen_id and not str(config.get("twitcasting_user_id") or "").strip():
                try:
                    save_payload["twitcasting_user_id"] = _validate_twitcasting_user_id_safe(verified_screen_id)
                except ValueError:
                    pass
            try:
                save_twitch_config(save_payload, raise_on_error=True)
            except ConfigCorruptError:
                self.send_html("""
                <html><body style="background:#111216;color:#f87171;font-family:sans-serif;padding:24px;">
                <h3>⚠️ 設定ファイル (twitch_config.json) が破損しているため保存できません</h3>
                <p style="color:#cbd5e1;"><code>twitch_config.json</code> を修正してから再度認可を実行してください。</p>
                </body></html>
                """, 409)
                return
            except Exception:
                self.send_html("""
                <html><body style="background:#111216;color:#f87171;font-family:sans-serif;padding:24px;">
                <h3>⚠️ トークンの保存に失敗しました</h3>
                <p style="color:#cbd5e1;">設定ファイル (<code>twitch_config.json</code>) の書き込みに失敗しました。ディスク容量やアクセス権を確認してから再度認可を実行してください。</p>
                </body></html>
                """, 500)
                return
            if _TWITCASTING_MANAGER is not None:
                _TWITCASTING_MANAGER.force_reconnect()

            display_account = html.escape(verified_name or verified_screen_id or config.get("twitcasting_user_id") or "認可済み")
            self.send_html(f"""
            <html><body style="background:#111216;color:#10b981;font-family:sans-serif;padding:32px;text-align:center;">
            <h2>✅ ツイキャス認可＆トークン保存が完了しました！</h2>
            <p style="color:#cbd5e1;">アカウント: <strong>{display_account}</strong></p>
            <p style="color:#94a3b8;">このタブを閉じて統合管理画面（<code>/admin/#integrations</code>）に戻ってください。</p>
            <script>
              try {{
                const bc = new BroadcastChannel('obs_widgets_twitcasting_auth_v1');
                bc.postMessage({{ type: 'auth_updated', timestamp: Date.now() }});
              }} catch (e) {{}}
              setTimeout(() => window.close(), 1500);
            </script>
            </body></html>
            """)
            return

        # 7. ミニドック用：周辺アプリ（VOICEVOX・veadotube mini・字幕ちゃん・YouTube）稼働ステータス一括取得
        if parsed.path == "/api/launcher/status":
            if get_all_launcher_status is None:
                self.send_json({"error": "Not Found"}, 404)
                return
            if not self._can_write():
                self.send_json({"error": "unauthorized: API token required"}, 401)
                return
            config = load_twitch_config()
            self.send_json(get_all_launcher_status(config))
            return

        # 8. PNGTuber: OBS 音声レベル SSE ストリーム・単発レベル・設定・設定画像取得 (読み取り専用、任意モジュール)
        if parsed.path == "/api/pngtuber/stream":
            if not _PNGTUBER_ENABLED:
                self.send_json({"error": "Not Found"}, 404)
                return
            avatar = (query.get("avatar", [""])[0] or "").strip()
            if not _register_pngtuber_stream(avatar=avatar):
                try:
                    self.send_response(503)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Retry-After", "2")
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": "too many sse streams"}).encode("utf-8"))
                except (BrokenPipeError, ConnectionResetError):
                    pass
                return
            self.close_connection = True
            try:
                try:
                    self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                except OSError:
                    pass
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("X-Accel-Buffering", "no")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.flush()

                last_seq = None
                while not _is_pngtuber_stopped():
                    changed, last_seq, payload = _wait_pngtuber_stream_update(
                        last_seq=last_seq,
                        timeout=2.0,
                        avatar=avatar,
                    )
                    if _is_pngtuber_stopped():
                        break
                    if changed and payload is not None:
                        chunk = f"data: {json.dumps(payload, separators=(',', ':'))}\n\n".encode("utf-8")
                    else:
                        chunk = b": keepalive\n\n"
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                _unregister_pngtuber_stream(avatar=avatar)
            return

        if parsed.path == "/api/pngtuber/level":
            if not _PNGTUBER_ENABLED:
                self.send_json({"error": "Not Found"}, 404)
                return
            avatar = (query.get("avatar", [""])[0] or "").strip()
            self.send_json(_get_pngtuber_level(avatar=avatar))
            return

        if parsed.path == "/api/pngtuber/config":
            if not _PNGTUBER_ENABLED:
                self.send_json({"error": "Not Found"}, 404)
                return
            avatar = (query.get("avatar", [""])[0] or "").strip()
            data = _get_pngtuber_client_config(avatar=avatar)
            if not self._can_write():
                data["obs_input_name"] = ""
                data["matched_input_name"] = ""
            self.send_json(data)
            return

        if parsed.path == "/api/pngtuber/inputs":
            if not _PNGTUBER_ENABLED:
                self.send_json({"error": "Not Found"}, 404)
                return
            if not self._can_write():
                self.send_json({"error": "unauthorized: API token required"}, 401)
                return
            refresh = (query.get("refresh", [""])[0] or "").strip().lower() in ("1", "true")
            self.send_json(_list_obs_audio_inputs(refresh=refresh))
            return

        if parsed.path == "/api/pngtuber/images":
            if not _PNGTUBER_ENABLED:
                self.send_json({"error": "Not Found"}, 404)
                return
            self.send_json({"images": _list_pngtuber_images()})
            return

        if parsed.path == "/api/pngtuber/mic-assignment":
            if not _PNGTUBER_MIC_ASSIGNMENT_ENABLED or not callable(_get_pngtuber_mic_assignment):
                self.send_json({"error": "Not Found"}, 404)
                return
            if not self._can_write():
                self.send_json({"error": "unauthorized: API token required"}, 401)
                return
            res = _get_pngtuber_mic_assignment()
            if isinstance(res, tuple) and len(res) == 2:
                self.send_json(res[0], res[1])
            else:
                self.send_json(res)
            return

        if unquoted_path.startswith("/api/pngtuber/image/"):
            if not _PNGTUBER_ENABLED:
                self.send_json({"error": "Not Found"}, 404)
                return
            avatar = (query.get("avatar", [""])[0] or "").strip()
            slot = unquoted_path[len("/api/pngtuber/image/"):]
            filepath, content_type = _resolve_pngtuber_image_file(slot, avatar=avatar)
            if not filepath or not content_type:
                self.send_json({"error": "Not Found"}, 404)
                return
            try:
                with open(filepath, "rb") as f:
                    img_bytes = f.read()
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(img_bytes)))
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(img_bytes)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except OSError:
                self.send_json({"error": "Not Found"}, 404)
            return

        # 9. CubaseBridge: テロップ状態 SSE ストリーム・単発状態 (読み取り専用、任意モジュール)
        if parsed.path == "/api/cubase-bridge/stream":
            if not _CUBASE_BRIDGE_ENABLED:
                self.send_json({"error": "Not Found"}, 404)
                return
            if not _register_cubase_stream():
                try:
                    self.send_response(503)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Retry-After", "2")
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": "too many sse streams"}).encode("utf-8"))
                except (BrokenPipeError, ConnectionResetError):
                    pass
                return
            self.close_connection = True
            try:
                try:
                    self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                except OSError:
                    pass
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("X-Accel-Buffering", "no")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.flush()

                last_seq = None
                last_visible = None
                while not _is_cubase_stopped():
                    changed, last_seq, payload = _wait_cubase_stream_update(
                        last_seq=last_seq,
                        timeout=2.0,
                        last_visible=last_visible,
                    )
                    if payload is not None:
                        last_visible = payload["visible"]
                    if changed and payload is not None:
                        chunk = f"data: {json.dumps(payload, separators=(',', ':'))}\n\n".encode("utf-8")
                    else:
                        chunk = b": keepalive\n\n"
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                _unregister_cubase_stream()
            return

        if parsed.path == "/api/cubase-bridge/state":
            if not _CUBASE_BRIDGE_ENABLED:
                self.send_json({"error": "Not Found"}, 404)
                return
            self.send_json(_get_cubase_state())
            return

        # 9-B. ChatCanvas: 共有画像状態 SSE ストリーム・単発状態・焼き込み済み画像取得 (読み取り専用)
        if parsed.path == "/api/chatcanvas/stream":
            if not _CHATCANVAS_ENABLED:
                self.send_json({"error": "Not Found"}, 404)
                return
            self.close_connection = True
            if not _register_chatcanvas_stream():
                try:
                    self.send_response(503)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Retry-After", "2")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": "too many sse streams"}).encode("utf-8"))
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                return
            try:
                try:
                    self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                except OSError:
                    pass
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("X-Accel-Buffering", "no")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.flush()

                last_seq = None
                while not _is_chatcanvas_stopped():
                    changed, last_seq, payload = _wait_chatcanvas_stream_update(
                        last_seq=last_seq,
                        timeout=2.0,
                    )
                    if _is_chatcanvas_stopped():
                        break
                    if changed and payload is not None:
                        chunk = f"data: {json.dumps(payload, separators=(',', ':'))}\n\n".encode("utf-8")
                    else:
                        chunk = b": keepalive\n\n"
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                _unregister_chatcanvas_stream()
            return

        if parsed.path == "/api/chatcanvas/state":
            if not _CHATCANVAS_ENABLED:
                self.send_json({"error": "Not Found"}, 404)
                return
            self.send_json(_get_chatcanvas_state())
            return

        if parsed.path == "/api/chatcanvas/image":
            if not _CHATCANVAS_ENABLED:
                self.send_json({"error": "Not Found"}, 404)
                return
            img_bytes, content_type = _get_chatcanvas_image()
            if not img_bytes or not content_type:
                self.send_json({"error": "Not Found"}, 404)
                return
            try:
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(img_bytes)))
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(img_bytes)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            return

        # 10. VoiceCommand: 設定・OBS リソース・実行履歴取得 (認証必須)
        if parsed.path in (
            "/api/voice-command/config",
            "/api/voice-command/obs-resources",
            "/api/voice-command/history",
        ):
            if not _VOICE_COMMAND_ENABLED:
                self.send_json({"error": "Not Found"}, 404)
                return
            if not self._can_write():
                self.send_json({"error": "unauthorized: API token required"}, 401)
                return
            if parsed.path == "/api/voice-command/config":
                self.send_json(_load_voice_command_config())
            elif parsed.path == "/api/voice-command/obs-resources":
                self.send_json(_get_voice_command_obs_resources())
            else:
                self.send_json({"history": _get_voice_command_history()})
            return

        # 11. 離席状態の現在値取得 (読み取り専用 GET)
        if parsed.path == "/api/comment-viewer/users":
            if self._is_null_origin():
                self.send_json({"error": "Forbidden"}, 403)
                return
            if not self._can_write():
                self.send_json({"error": "unauthorized: API token required"}, 401)
                return
            if not _COMMENT_VIEWER_USERS_ENABLED or list_comment_viewer_users is None:
                self.send_json({"error": "comment_viewer_users is not available"}, 404)
                return
            self.send_json({"users": list_comment_viewer_users()})
            return

        if parsed.path == "/api/comment-viewer/status":
            snap = dict(_get_comment_viewer_status_snapshot())
            snap["config_status"] = self._visible_config_status()
            self.send_json(snap)
            return

        if parsed.path == "/api/away-state":
            if not _AWAY_STATE_ENABLED:
                self.send_json({"error": "Not Found"}, 404)
                return
            self.send_json(_get_away_state())
            return

        # 12. TTS 読み上げ状態の集約取得 (読み取り専用 GET, Issue #81)
        if parsed.path == "/api/tts/status":
            if not _TTS_STATE_ENABLED or _get_tts_status is None:
                self.send_json({"error": "Not Found"}, 404)
                return
            self.send_json(_get_tts_status())
            return

        # 13. OBS WebSocket 接続状態プローブ (GET /api/obs/status, Issue #184)
        #   localhost または有効な API トークンのみ許可。LAN 未認証や不正 Origin は OBS へ接続せず 403。
        if parsed.path == "/api/obs/status":
            if self._is_null_origin() or self._is_cross_origin_without_token() or not self._can_write():
                self.send_json({"error": "Forbidden"}, 403)
                return
            force_vals = query.get("force", [])
            force = any(str(v).strip() in ("1", "true", "yes") for v in force_vals)
            self._handle_obs_status(force=force)
            return

        # 14. OBS WebSocket Hub API (Issue #192 Phase 1 / #194 Phase 2a / #197 WebSocket 配信 & 観測可能性)
        #   既存認可境界（localhost または有効 API トークン、不正/多値/null Origin は 403）を踏襲する。
        if parsed.path == "/api/obs/hub/state":
            if not self._require_obs_hub_access():
                return
            if not _OBS_HUB_ENABLED or _get_obs_hub_snapshot is None:
                self.send_json({"ok": False, "error": "OBS Hub is unavailable"}, 503)
                return
            snap = _get_obs_hub_snapshot()
            snap["server"] = {
                "http_slots": self._get_http_slot_metrics(),
                "active_threads": threading.active_count(),
                "config_requests": get_config_request_metrics(),
            }
            self.send_json(snap)
            return

        if parsed.path == "/api/obs/hub/ws":
            self._handle_obs_hub_ws(query)
            return

        if parsed.path == "/api/obs/hub/stream":
            if not self._require_obs_hub_access(close_on_reject=True):
                return
            if not _OBS_HUB_ENABLED or _open_obs_hub_stream is None or _close_obs_hub_stream is None:
                self.close_connection = True
                self.send_json({"error": "OBS Hub is unavailable"}, 503)
                return
            self.close_connection = True
            event_filter = query.get("events", None)
            sub = _open_obs_hub_stream(event_filter=event_filter)
            if sub is None:
                try:
                    self.send_response(503)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Retry-After", "2")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": "too many sse streams"}).encode("utf-8"))
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                return
            try:
                try:
                    self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                except OSError:
                    pass
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("X-Accel-Buffering", "no")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.flush()

                while True:
                    item = sub.pop_event(timeout=_OBS_HUB_HEARTBEAT_SEC)
                    if item is False:
                        break
                    if item is None:
                        chunk = b": heartbeat\n\n"
                    else:
                        ev_name, ev_payload = item
                        data_json = json.dumps(ev_payload, ensure_ascii=False, separators=(",", ":"))
                        chunk = f"event: {ev_name}\ndata: {data_json}\n\n".encode("utf-8")
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                _close_obs_hub_stream(sub)
            return

        static_unquoted_path = urllib.parse.unquote(parsed.path)
        if not self._is_static_request_allowed(static_unquoted_path):
            self.send_json({"error": "Forbidden"}, 403)
            return
        if self._maybe_serve_missing_env_local_js(static_unquoted_path, head_only=False):
            return

        super().do_GET()

    def _get_http_slot_metrics(self):
        """HTTP サーバーの同時接続スロット使用数・上限・拒否数を取得する (Issue #197)。"""
        all_fn = getattr(self.server, "get_all_http_slot_metrics", None)
        if callable(all_fn):
            try:
                return dict(all_fn())
            except Exception:
                pass
        fn = getattr(self.server, "get_http_slot_metrics", None)
        if callable(fn):
            try:
                return dict(fn())
            except Exception:
                pass
        return {"active": 0, "limit": 0, "rejected": 0}

    def _authenticate_obs_hub_ws(self, ws_conn):
        """非ローカル / 未認証 WS 接続の first-message auth を 3 秒以内で検証する。"""
        deadline = time.monotonic() + max(0.05, float(_OBS_HUB_WS_AUTH_TIMEOUT_SEC))
        while True:
            if _is_obs_hub_stopped is not None and _is_obs_hub_stopped():
                ws_conn.send_close(_ws_server.CLOSE_GOING_AWAY, "hub stopped")
                return False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                ws_conn.send_close(_ws_server.CLOSE_UNAUTHORIZED, "auth timeout")
                return False
            msg = ws_conn.recv_message(timeout=min(0.2, remaining))
            if msg is None:
                continue
            opcode, data = msg
            if opcode != _ws_server.OPCODE_TEXT:
                ws_conn.send_close(_ws_server.CLOSE_UNAUTHORIZED, "unauthorized")
                return False
            try:
                parsed_msg = json.loads(data)
            except (ValueError, TypeError):
                ws_conn.send_close(_ws_server.CLOSE_UNAUTHORIZED, "unauthorized")
                return False
            if not isinstance(parsed_msg, dict) or parsed_msg.get("type") != "auth":
                ws_conn.send_close(_ws_server.CLOSE_UNAUTHORIZED, "unauthorized")
                return False
            provided = parsed_msg.get("token")
            expected = get_or_create_api_token()
            if (
                not isinstance(provided, str)
                or not provided
                or not expected
                or not hmac.compare_digest(provided, expected)
            ):
                ws_conn.send_close(_ws_server.CLOSE_UNAUTHORIZED, "unauthorized")
                return False
            return True

    def _handle_obs_hub_ws(self, query):
        """GET /api/obs/hub/ws: OBS Hub 状態配信の RFC 6455 WebSocket エンドポイント (Issue #197)。

        HTTP (:8080 / ws://) および TLS (:8443 / wss://) の両方で動作する。
        - URL クエリへのトークン付与は明示拒否 (400) しログにも残さない。
        - Origin: null および多値 Origin を含む任意の非同一オリジンは 101 応答前に 403 で拒否する。
        - ローカル接続 (または有効な X-Widget-Token ヘッダ所持) は 101 応答後に即座に購読開始する。
        - 非ローカル (LAN / iPad Safari 等) は 101 応答後に 3 秒以内の first-message auth を要求し、
          認証成功まで購読登録・snapshot 送信を行わない（拒否時副作用なし）。
        """
        # 1. URL クエリへのトークン露出禁止
        if any(str(k).lower() in _OBS_HUB_WS_FORBIDDEN_QUERY_KEYS for k in (query or {}).keys()):
            self.close_connection = True
            self.send_json({"error": "token in query is not allowed"}, 400)
            return

        # 2. Origin 検査（null Origin および多値ヘッダ全件検査）
        if self._is_null_origin():
            self.close_connection = True
            self.send_json({"error": "Forbidden"}, 403)
            return
        origins = [o for o in self._all_origins() if o]
        if any(not self._is_same_request_origin(o) for o in origins):
            self.close_connection = True
            self.send_json({"error": "Forbidden"}, 403)
            return

        # 3. RFC 6455 ハンドシェイクヘッダ検証 & モジュール可用性確認
        if _ws_server is None:
            self.close_connection = True
            self.send_json({"error": "OBS Hub WebSocket is unavailable"}, 503)
            return
        ok_hs, key_or_err = _ws_server.validate_handshake_headers(self.headers)
        if not ok_hs:
            self.close_connection = True
            self.send_json({"error": key_or_err}, 400)
            return

        # 4. Hub 可用性確認
        if not _OBS_HUB_ENABLED or _open_obs_hub_ws_stream is None or _close_obs_hub_ws_stream is None:
            self.close_connection = True
            self.send_json({"error": "OBS Hub is unavailable"}, 503)
            return

        event_filter = (query or {}).get("events", None)
        authenticated = self._client_is_local() or self._has_valid_api_token()
        sub = None
        wake_r = None
        wake_w = None
        ws_conn = None

        # ローカル接続（またはヘッダ認証済み）は 101 応答前に購読枠を確保し、上限超過時は HTTP 503 で即返却する
        if authenticated:
            sub = _open_obs_hub_ws_stream(event_filter=event_filter)
            if sub is None:
                self.close_connection = True
                try:
                    self.send_response(503)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Retry-After", "2")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": "too many ws streams"}).encode("utf-8"))
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                return

        self.close_connection = True
        try:
            try:
                self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
            try:
                self.connection.settimeout(_OBS_HUB_WS_SOCKET_TIMEOUT_SEC)
            except OSError:
                pass

            initial_buf = _ws_server.extract_buffered_bytes(self.connection, self.rfile)
            self.connection.sendall(_ws_server.build_handshake_response(key_or_err))
            self.log_request(101)

            ws_conn = _ws_server.WebSocketConnection(self.connection, initial_buffer=initial_buf)

            # 5. 非ローカル接続の first-message auth（失敗時は購読登録を行わず Close 4001 で終了）
            if not authenticated:
                if not self._authenticate_obs_hub_ws(ws_conn):
                    return
                sub = _open_obs_hub_ws_stream(event_filter=event_filter)
                if sub is None:
                    ws_conn.send_close(_ws_server.CLOSE_TRY_AGAIN_LATER, "too many ws streams")
                    return

            # 6. 購読イベント即時起床用ソケットペア（失敗時は短期ポーリングへフォールバック）
            try:
                wake_r, wake_w = socket.socketpair()
                wake_r.setblocking(False)
                wake_w.setblocking(False)

                def _wake():
                    try:
                        wake_w.send(b"\x01")
                    except OSError:
                        pass

                sub.set_on_notify(_wake)
            except OSError:
                for s in (wake_r, wake_w):
                    if s is not None:
                        try:
                            s.close()
                        except OSError:
                            pass
                wake_r = None
                wake_w = None

            # 7. 双方向イベント配信・Ping/Pong 心拍ループ
            heartbeat_sec = max(0.02, float(_OBS_HUB_HEARTBEAT_SEC))
            max_missed_pongs = max(1, int(_OBS_HUB_WS_MAX_MISSED_PONGS))
            next_ping_at = time.monotonic() + heartbeat_sec
            unanswered_pings = 0
            last_pong_count = ws_conn.pong_count

            def _drain_ws_nonblocking():
                nonlocal last_pong_count, unanswered_pings
                hit_limit = True
                for _ in range(32):
                    if ws_conn.recv_message(timeout=0) is None:
                        hit_limit = False
                        break
                if ws_conn.pong_count != last_pong_count:
                    last_pong_count = ws_conn.pong_count
                    unanswered_pings = 0
                return hit_limit

            # ハンドシェイク直後にパイプライン到着していた先読みフレームを初回のみ消化
            has_more_frames = _drain_ws_nonblocking() if ws_conn.has_buffered_data() else False

            while True:
                # 7a. Hub → クライアントのイベントをすべて送出
                while True:
                    item = sub.pop_event(timeout=0)
                    if item is False:
                        ws_conn.send_close(_ws_server.CLOSE_GOING_AWAY, "hub stopped")
                        return
                    if item is None:
                        break
                    ev_name, ev_payload = item
                    ws_conn.send_json({"event": ev_name, "data": ev_payload})

                if ws_conn.pong_count != last_pong_count:
                    last_pong_count = ws_conn.pong_count
                    unanswered_pings = 0

                # 7b. 定期 Ping 送出および片方向断 (half-open) 検知
                now = time.monotonic()
                if now >= next_ping_at:
                    if unanswered_pings >= max_missed_pongs:
                        ws_conn.send_close(_ws_server.CLOSE_GOING_AWAY, "ping timeout")
                        return
                    ws_conn.send_ping(b"hb")
                    unanswered_pings += 1
                    next_ping_at = now + heartbeat_sec

                # 7c. TLS pending() または前回ドレイン上限到達時の未消化フレームを即時消化
                # 不完全フレームのみ残っている場合は _drain_ws_nonblocking() が False を返し、
                # 必ず 7d の select.select 待機へ落としてビジーループを防ぐ
                if has_more_frames or ws_conn.has_tls_pending():
                    has_more_frames = _drain_ws_nonblocking()
                    if has_more_frames or ws_conn.has_tls_pending():
                        continue

                if sub.has_pending():
                    continue

                # 7d. 次のイベント到着・クライアントフレーム・Ping 時刻まで待機
                wait_sec = max(0.01, next_ping_at - time.monotonic())
                if wake_r is not None:
                    readable, _, _ = select.select([self.connection, wake_r], [], [], wait_sec)
                    if wake_r in readable:
                        try:
                            while wake_r.recv(1024):
                                pass
                        except OSError:
                            pass
                else:
                    readable, _, _ = select.select([self.connection], [], [], min(0.05, wait_sec))

                if self.connection in readable:
                    has_more_frames = _drain_ws_nonblocking()
        except (
            _ws_server.WebSocketClosed,
            _ws_server.WebSocketProtocolError,
            BrokenPipeError,
            ConnectionResetError,
            OSError,
            ValueError,
        ):
            pass
        finally:
            if sub is not None:
                try:
                    sub.set_on_notify(None)
                except Exception:
                    pass
                _close_obs_hub_ws_stream(sub)
            for s in (wake_r, wake_w):
                if s is not None:
                    try:
                        s.close()
                    except OSError:
                        pass

    def _handle_obs_status(self, force=False):
        """GET /api/obs/status: 保存済み設定で OBS WebSocket の Hello/Identify 認証疎通を軽量確認する。"""
        cfg_status = self._visible_config_status()
        if isinstance(cfg_status, dict) and cfg_status.get("status") == "corrupt":
            self.send_json({
                "ok": False,
                "reason": "config_corrupt",
                "message": "設定ファイルが破損しているため OBS 接続確認を停止しています。",
                "port": None,
                "checked_at": time.time(),
                "cached": False,
            })
            return

        if not _OBS_WS_CLIENT_ENABLED or _ObsWebSocketClient is None:
            self.send_json({
                "ok": False,
                "reason": "unavailable",
                "message": "OBS 接続確認モジュールが利用できません。",
                "port": None,
                "checked_at": time.time(),
                "cached": False,
            }, 503)
            return

        config = load_twitch_config()
        raw_port = config.get("obs_ws_port", OBS_WS_UPSTREAM_PORT)
        try:
            port = validate_obs_ws_port(raw_port)
        except Exception:
            port = OBS_WS_UPSTREAM_PORT
        password = config.get("obs_password", "") or read_env_local_obs_password()
        key = _obs_status_cache_key(port, password)

        # Phase 2b-Public (#205): force=False かつ Hub 稼働中で確定状態なら
        # スナップショットから即応答し、都度 TCP プローブ接続を避ける。
        if (
            not force
            and _OBS_HUB_ENABLED
            and callable(_is_obs_hub_running)
            and _is_obs_hub_running()
            and callable(_get_obs_hub_snapshot)
        ):
            hub_result = self._obs_status_from_hub_snapshot(port)
            if hub_result is not None:
                self.send_json(hub_result)
                return

        global _obs_status_inflight
        wait_inflight = None
        my_inflight = None
        with _obs_status_lock:
            now_mono = time.monotonic()
            if (
                not force
                and _obs_status_cache["key"] == key
                and _obs_status_cache["result"] is not None
                and now_mono < _obs_status_cache["expires_at"]
            ):
                cached_res = dict(_obs_status_cache["result"])
                cached_res["cached"] = True
                self.send_json(cached_res)
                return

            if (
                _obs_status_inflight is not None
                and _obs_status_inflight["key"] == key
                and _obs_status_inflight["gen"] == _obs_status_cache_gen
            ):
                wait_inflight = _obs_status_inflight
            else:
                my_inflight = {
                    "key": key,
                    "gen": _obs_status_cache_gen,
                    "event": threading.Event(),
                    "result": None,
                }
                _obs_status_inflight = my_inflight

        if wait_inflight is not None:
            wait_inflight["event"].wait(timeout=_OBS_STATUS_PROBE_TIMEOUT_SEC + 1.5)
            shared_res = wait_inflight.get("result")
            if isinstance(shared_res, dict):
                out = dict(shared_res)
                out["cached"] = True
                self.send_json(out)
                return
            self.send_json({
                "ok": False,
                "reason": "timeout",
                "message": "OBS 接続状態の確認がタイムアウトしました。再度お試しください。",
                "port": port,
                "checked_at": time.time(),
                "cached": False,
            })
            return

        result = None
        try:
            with _ObsWebSocketClient(
                host=OBS_WS_UPSTREAM_HOST,
                port=port,
                password=password,
                timeout=_OBS_STATUS_PROBE_TIMEOUT_SEC,
            ) as _client:
                pass
            result = {
                "ok": True,
                "reason": "ok",
                "message": "OBS WebSocket に接続できています。",
                "port": port,
                "checked_at": time.time(),
                "cached": False,
            }
        except Exception as exc:
            reason, message = self._classify_obs_test_error(exc)
            result = {
                "ok": False,
                "reason": reason,
                "message": message,
                "port": port,
                "checked_at": time.time(),
                "cached": False,
            }
        finally:
            with _obs_status_lock:
                if result is None:
                    result = {
                        "ok": False,
                        "reason": "connection_error",
                        "message": "OBS への接続に失敗しました。OBS の状態と接続設定を確認してください。",
                        "port": port,
                        "checked_at": time.time(),
                        "cached": False,
                    }
                my_inflight["result"] = dict(result)
                if _obs_status_cache_gen == my_inflight["gen"]:
                    _obs_status_cache["key"] = key
                    _obs_status_cache["result"] = dict(result)
                    _obs_status_cache["expires_at"] = time.monotonic() + _OBS_STATUS_CACHE_TTL_SEC
                if _obs_status_inflight is my_inflight:
                    _obs_status_inflight = None
                my_inflight["event"].set()

        self.send_json(result)

    def _handle_obs_test(self, req_data):
        """POST /api/obs/test: OBS WebSocket v5 への接続テストを実行し、シーン/ソース候補または失敗理由を返す。"""
        if not _OBS_WS_CLIENT_ENABLED or _ObsWebSocketClient is None:
            self.send_json({
                "ok": False,
                "reason": "unavailable",
                "message": "OBS 接続テストモジュールが利用できません。",
            }, 503)
            return

        config = load_twitch_config()
        raw_port = req_data.get("obs_ws_port")
        if raw_port is None or raw_port == "":
            port = config.get("obs_ws_port", OBS_WS_UPSTREAM_PORT)
        else:
            try:
                port = validate_obs_ws_port(raw_port)
            except ValueError as exc:
                self.send_json({"error": str(exc)}, 400)
                return

        use_empty_password = bool(req_data.get("use_empty_password") is True)
        if "obs_password" in req_data and req_data["obs_password"] is not None:
            try:
                pw_input = validate_obs_password(req_data["obs_password"])
            except ValueError as exc:
                self.send_json({"error": str(exc)}, 400)
                return
            if pw_input != "" or use_empty_password:
                password = pw_input
            else:
                password = config.get("obs_password", "") or read_env_local_obs_password()
        else:
            password = "" if use_empty_password else (config.get("obs_password", "") or read_env_local_obs_password())

        try:
            saved_port = validate_obs_ws_port(config.get("obs_ws_port", OBS_WS_UPSTREAM_PORT))
        except Exception:
            saved_port = OBS_WS_UPSTREAM_PORT
        saved_password = config.get("obs_password", "") or read_env_local_obs_password()
        same_as_saved = (port == saved_port and password == saved_password)

        try:
            with _ObsWebSocketClient(
                host=OBS_WS_UPSTREAM_HOST,
                port=port,
                password=password,
                timeout=3.0,
            ) as client:
                raw_scenes = client.get_scene_list()
                raw_inputs = client.get_input_list()
        except Exception as exc:
            if same_as_saved:
                _invalidate_obs_status_cache()
            reason, message = self._classify_obs_test_error(exc)
            self.send_json({
                "ok": False,
                "reason": reason,
                "message": message,
                "port": port,
            })
            return

        if same_as_saved:
            _invalidate_obs_status_cache()

        scenes = []
        if isinstance(raw_scenes, list):
            for s in raw_scenes:
                if isinstance(s, dict) and isinstance(s.get("sceneName"), str) and s["sceneName"]:
                    scenes.append(s["sceneName"])
        sources = []
        if isinstance(raw_inputs, list):
            for inp in raw_inputs:
                if isinstance(inp, dict) and isinstance(inp.get("inputName"), str) and inp["inputName"]:
                    sources.append({
                        "name": inp["inputName"],
                        "kind": str(inp.get("inputKind") or ""),
                    })

        self.send_json({
            "ok": True,
            "port": port,
            "scenes": scenes,
            "sources": sources,
        })

    def _build_hub_error_dict(self, category, retryable=False, obs_code=None, message=None):
        if _make_hub_error is not None:
            return _make_hub_error(
                category,
                retryable=retryable,
                obs_code=obs_code,
                message=message,
            )
        return {
            "category": category,
            "retryable": bool(retryable),
            "obs_code": obs_code,
            "close_code": None,
            "message": message or category,
        }

    def _get_current_hub_epoch(self):
        if _OBS_HUB_ENABLED and _get_obs_hub_snapshot is not None:
            try:
                snap = _get_obs_hub_snapshot()
                if isinstance(snap, dict) and isinstance(snap.get("epoch"), int):
                    return snap["epoch"]
            except Exception:
                return 0
        return 0

    def _handle_obs_hub_batch(self, json_valid, req_data):
        """POST /api/obs/hub/batch: 全要素ホワイトリスト検証付きで op=8 RequestBatch を実行する。"""
        if not self._require_obs_hub_access(close_on_reject=True):
            return
        cur_epoch = self._get_current_hub_epoch()

        if not json_valid or not isinstance(req_data, dict):
            self.send_json(
                {
                    "ok": False,
                    "epoch": cur_epoch,
                    "error": self._build_hub_error_dict(
                        "invalid_request",
                        retryable=False,
                        message="リクエストボディは有効な JSON オブジェクトである必要があります。",
                    ),
                },
                400,
            )
            return

        raw_requests = req_data.get("requests")
        if not isinstance(raw_requests, list) or len(raw_requests) == 0:
            self.send_json(
                {
                    "ok": False,
                    "epoch": cur_epoch,
                    "error": self._build_hub_error_dict(
                        "invalid_request",
                        retryable=False,
                        message="requests は 1 件以上の配列で指定してください。",
                    ),
                },
                400,
            )
            return
        if len(raw_requests) > _MAX_HUB_BATCH_REQUESTS:
            self.send_json(
                {
                    "ok": False,
                    "epoch": cur_epoch,
                    "error": self._build_hub_error_dict(
                        "invalid_request",
                        retryable=False,
                        message=f"requests は最大 {_MAX_HUB_BATCH_REQUESTS} 件までです。",
                    ),
                },
                400,
            )
            return

        # 全要素の事前検証（1 件でもホワイトリスト外なら全体 403・副作用ゼロ）
        first_invalid_msg = None
        forbidden_found = False
        for idx, item in enumerate(raw_requests):
            if not isinstance(item, dict):
                if first_invalid_msg is None:
                    first_invalid_msg = f"requests[{idx}] は JSON オブジェクトである必要があります。"
                continue
            raw_type = item.get("request_type")
            if not isinstance(raw_type, str) or not raw_type.strip():
                if first_invalid_msg is None:
                    first_invalid_msg = f"requests[{idx}].request_type は空でない文字列で指定してください。"
                continue
            req_type = raw_type.strip()
            if req_type not in _ALLOWED_HUB_COMMANDS:
                forbidden_found = True
                continue
            if "request_data" in item and not isinstance(item["request_data"], dict):
                if first_invalid_msg is None:
                    first_invalid_msg = f"requests[{idx}].request_data は JSON オブジェクトで指定してください。"
                continue
            if "request_id" in item and item["request_id"] is not None:
                raw_id = item["request_id"]
                if not isinstance(raw_id, str) or not raw_id.strip():
                    if first_invalid_msg is None:
                        first_invalid_msg = f"requests[{idx}].request_id は空でない文字列で指定してください。"
                    continue

        if forbidden_found:
            self.close_connection = True
            self.send_json(
                {
                    "ok": False,
                    "epoch": cur_epoch,
                    "error": self._build_hub_error_dict("forbidden_command", retryable=False),
                },
                403,
            )
            return
        if first_invalid_msg is not None:
            self.send_json(
                {
                    "ok": False,
                    "epoch": cur_epoch,
                    "error": self._build_hub_error_dict(
                        "invalid_request",
                        retryable=False,
                        message=first_invalid_msg,
                    ),
                },
                400,
            )
            return

        halt_on_failure = False
        if "halt_on_failure" in req_data:
            if not isinstance(req_data["halt_on_failure"], bool):
                self.send_json(
                    {
                        "ok": False,
                        "epoch": cur_epoch,
                        "error": self._build_hub_error_dict(
                            "invalid_request",
                            retryable=False,
                            message="halt_on_failure は真偽値で指定してください。",
                        ),
                    },
                    400,
                )
                return
            halt_on_failure = req_data["halt_on_failure"]

        execution_type = 0
        if "execution_type" in req_data:
            raw_exec = req_data["execution_type"]
            if (
                isinstance(raw_exec, bool)
                or not isinstance(raw_exec, int)
                or raw_exec not in _ALLOWED_BATCH_EXECUTION_TYPES
            ):
                self.send_json(
                    {
                        "ok": False,
                        "epoch": cur_epoch,
                        "error": self._build_hub_error_dict(
                            "invalid_request",
                            retryable=False,
                            message="execution_type が不正です。",
                        ),
                    },
                    400,
                )
                return
            execution_type = raw_exec

        timeout_ms = _DEFAULT_HUB_COMMAND_TIMEOUT_MS
        if "timeout_ms" in req_data:
            raw_timeout = req_data["timeout_ms"]
            if (
                isinstance(raw_timeout, bool)
                or not isinstance(raw_timeout, (int, float))
                or not math.isfinite(raw_timeout)
            ):
                self.send_json(
                    {
                        "ok": False,
                        "epoch": cur_epoch,
                        "error": self._build_hub_error_dict(
                            "invalid_request",
                            retryable=False,
                            message="timeout_ms は有限な数値で指定してください。",
                        ),
                    },
                    400,
                )
                return
            timeout_ms = max(
                _MIN_HUB_COMMAND_TIMEOUT_MS,
                min(_MAX_HUB_COMMAND_TIMEOUT_MS, float(raw_timeout)),
            )

        if not _OBS_HUB_ENABLED or _send_obs_hub_batch is None:
            self.send_json(
                {
                    "ok": False,
                    "epoch": cur_epoch,
                    "error": self._build_hub_error_dict("hub_disconnected", retryable=True),
                },
                503,
            )
            return

        try:
            batch_epoch, batch_results = _send_obs_hub_batch(
                raw_requests,
                halt_on_failure=halt_on_failure,
                execution_type=execution_type,
                timeout=timeout_ms / 1000.0,
            )
            self.send_json({"ok": True, "epoch": batch_epoch, "results": batch_results}, 200)
        except _ObsHubCommandError as exc:
            err_epoch = exc.epoch if isinstance(getattr(exc, "epoch", None), int) else cur_epoch
            cat = exc.category
            if cat == "invalid_request":
                status_code = 400
            elif cat == "forbidden_command":
                self.close_connection = True
                status_code = 403
            elif cat == "timeout":
                status_code = 504
            elif cat in ("obs_transient", "obs_permanent"):
                status_code = 200
            else:
                status_code = 503
            self.send_json(
                {"ok": False, "epoch": err_epoch, "error": exc.error_info},
                status_code,
            )
        except Exception:
            self.send_json(
                {
                    "ok": False,
                    "epoch": cur_epoch,
                    "error": self._build_hub_error_dict("hub_disconnected", retryable=True),
                },
                503,
            )

    def _handle_obs_screenshot(self, json_valid, req_data):
        """POST /api/obs/screenshot: Hub キュー非占有の独立単発接続で GetSourceScreenshot を実行する。"""
        if not self._require_obs_hub_access(close_on_reject=True):
            return

        if not json_valid or not isinstance(req_data, dict):
            self.send_json(
                {
                    "ok": False,
                    "error": self._build_hub_error_dict(
                        "invalid_request",
                        retryable=False,
                        message="リクエストボディは有効な JSON オブジェクトである必要があります。",
                    ),
                },
                400,
            )
            return

        raw_source = req_data.get("source_name")
        if not isinstance(raw_source, str) or not raw_source.strip():
            self.send_json(
                {
                    "ok": False,
                    "error": self._build_hub_error_dict(
                        "invalid_request",
                        retryable=False,
                        message="source_name は空でない文字列で指定してください。",
                    ),
                },
                400,
            )
            return
        source_name = raw_source.strip()

        image_format = "jpeg"
        if "image_format" in req_data and req_data["image_format"] is not None:
            raw_fmt = req_data["image_format"]
            if not isinstance(raw_fmt, str) or not raw_fmt.strip():
                self.send_json(
                    {
                        "ok": False,
                        "error": self._build_hub_error_dict(
                            "invalid_request",
                            retryable=False,
                            message="image_format は jpeg または png で指定してください。",
                        ),
                    },
                    400,
                )
                return
            fmt_norm = raw_fmt.strip().lower()
            if fmt_norm not in _OBS_SCREENSHOT_ALLOWED_FORMATS:
                self.send_json(
                    {
                        "ok": False,
                        "error": self._build_hub_error_dict(
                            "invalid_request",
                            retryable=False,
                            message="image_format は jpeg または png で指定してください。",
                        ),
                    },
                    400,
                )
                return
            image_format = fmt_norm

        def _parse_positive_clamped(key, max_val):
            if key not in req_data or req_data[key] is None:
                return True, None
            raw_v = req_data[key]
            if (
                isinstance(raw_v, bool)
                or not isinstance(raw_v, (int, float))
                or not math.isfinite(raw_v)
                or raw_v <= 0
            ):
                return False, None
            return True, max(1, min(max_val, int(round(raw_v))))

        ok_w, image_width = _parse_positive_clamped("image_width", _OBS_SCREENSHOT_MAX_WIDTH)
        if not ok_w:
            self.send_json(
                {
                    "ok": False,
                    "error": self._build_hub_error_dict(
                        "invalid_request",
                        retryable=False,
                        message="image_width は正の有限な数値で指定してください。",
                    ),
                },
                400,
            )
            return

        ok_h, image_height = _parse_positive_clamped("image_height", _OBS_SCREENSHOT_MAX_HEIGHT)
        if not ok_h:
            self.send_json(
                {
                    "ok": False,
                    "error": self._build_hub_error_dict(
                        "invalid_request",
                        retryable=False,
                        message="image_height は正の有限な数値で指定してください。",
                    ),
                },
                400,
            )
            return

        image_quality = None
        if "image_compression_quality" in req_data and req_data["image_compression_quality"] is not None:
            raw_q = req_data["image_compression_quality"]
            if (
                isinstance(raw_q, bool)
                or not isinstance(raw_q, (int, float))
                or not math.isfinite(raw_q)
            ):
                self.send_json(
                    {
                        "ok": False,
                        "error": self._build_hub_error_dict(
                            "invalid_request",
                            retryable=False,
                            message="image_compression_quality は有限な数値で指定してください。",
                        ),
                    },
                    400,
                )
                return
            image_quality = max(
                _OBS_SCREENSHOT_MIN_QUALITY,
                min(_OBS_SCREENSHOT_MAX_QUALITY, int(round(raw_q))),
            )

        timeout_ms = _OBS_SCREENSHOT_DEFAULT_TIMEOUT_MS
        if "timeout_ms" in req_data and req_data["timeout_ms"] is not None:
            raw_t = req_data["timeout_ms"]
            if (
                isinstance(raw_t, bool)
                or not isinstance(raw_t, (int, float))
                or not math.isfinite(raw_t)
            ):
                self.send_json(
                    {
                        "ok": False,
                        "error": self._build_hub_error_dict(
                            "invalid_request",
                            retryable=False,
                            message="timeout_ms は有限な数値で指定してください。",
                        ),
                    },
                    400,
                )
                return
            timeout_ms = max(
                _OBS_SCREENSHOT_MIN_TIMEOUT_MS,
                min(_OBS_SCREENSHOT_MAX_TIMEOUT_MS, float(raw_t)),
            )

        # ST-2: 設定ファイル破損時は OBS へ接続せず停止する
        cfg_status = get_twitch_config_status()
        if isinstance(cfg_status, dict) and cfg_status.get("status") == "corrupt":
            self.send_json(
                {
                    "ok": False,
                    "error": self._build_hub_error_dict("config_corrupt", retryable=False),
                },
                503,
            )
            return

        if not _OBS_WS_CLIENT_ENABLED or _ObsWebSocketClient is None:
            self.send_json(
                {
                    "ok": False,
                    "error": self._build_hub_error_dict(
                        "unavailable",
                        retryable=False,
                        message="OBS スクリーンショットモジュールが利用できません。",
                    ),
                },
                503,
            )
            return

        if not _obs_screenshot_semaphore.acquire(blocking=False):
            body = json.dumps(
                {
                    "ok": False,
                    "error": self._build_hub_error_dict(
                        "screenshot_busy",
                        retryable=True,
                        message="スクリーンショット取得が混雑しています。しばらくして再試行してください。",
                    ),
                },
                ensure_ascii=False,
            ).encode("utf-8")
            try:
                self.send_response(429)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Retry-After", "1")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            return

        try:
            config = load_twitch_config()
            if not isinstance(config, dict):
                config = {}
            raw_host = config.get("obs_ws_host")
            host = raw_host.strip() if isinstance(raw_host, str) and raw_host.strip() else OBS_WS_UPSTREAM_HOST
            try:
                port = validate_obs_ws_port(config.get("obs_ws_port", OBS_WS_UPSTREAM_PORT))
            except Exception:
                port = OBS_WS_UPSTREAM_PORT
            password = config.get("obs_password", "") or read_env_local_obs_password()

            req_payload = {
                "sourceName": source_name,
                "imageFormat": image_format,
            }
            if image_width is not None:
                req_payload["imageWidth"] = image_width
            if image_height is not None:
                req_payload["imageHeight"] = image_height
            if image_quality is not None:
                req_payload["imageCompressionQuality"] = image_quality

            with _ObsWebSocketClient(
                host=host,
                port=port,
                password=password,
                timeout=timeout_ms / 1000.0,
            ) as client:
                data = client.request("GetSourceScreenshot", req_payload)

            image_data = data.get("imageData") if isinstance(data, dict) else None
            if not isinstance(image_data, str) or not image_data:
                self.send_json(
                    {
                        "ok": False,
                        "error": self._build_hub_error_dict(
                            "obs_transient",
                            retryable=True,
                            message="ソースから画像を取得できませんでした。",
                        ),
                    },
                    200,
                )
                return

            self.send_json(
                {
                    "ok": True,
                    "image_data": image_data,
                    "image_format": image_format,
                },
                200,
            )
        except Exception as exc:
            if _classify_obs_error is not None:
                err_info = _classify_obs_error(exc, is_request=True)
            else:
                err_info = self._build_hub_error_dict("not_running", retryable=True)
            cat = err_info.get("category")
            if cat == "timeout":
                status_code = 504
            elif cat in ("obs_transient", "obs_permanent"):
                status_code = 200
            else:
                status_code = 503
            self.send_json({"ok": False, "error": err_info}, status_code)
        finally:
            _obs_screenshot_semaphore.release()

    @classmethod
    def _obs_status_from_hub_snapshot(cls, expected_port):
        """稼働中 OBS Hub のスナップショットが確定状態なら /api/obs/status 応答辞書を返す。

        config_corrupt は呼び出し元の _visible_config_status() で実ファイル状態を即時判定済みのため、
        ここで state == "config_corrupt" を見つけた場合は修復直後の古いスナップショットとみなし None を返す。
        """
        try:
            snap = _get_obs_hub_snapshot()
        except Exception:
            return None
        if not isinstance(snap, dict):
            return None

        state = snap.get("state")
        checked_at = snap.get("updated_at")
        if not isinstance(checked_at, (int, float)) or isinstance(checked_at, bool):
            checked_at = time.time()

        # 呼び出し元で _visible_config_status() != "corrupt" を確認済みのため、
        # Hub 側の config_corrupt は修復直後の stale 状態としてフォールバックさせる。
        if state == "config_corrupt":
            return None

        obs_info = snap.get("obs") if isinstance(snap.get("obs"), dict) else {}
        if obs_info.get("port") != expected_port:
            return None

        if state == "connected":
            return {
                "ok": True,
                "reason": "ok",
                "message": "OBS WebSocket に接続できています。",
                "port": expected_port,
                "checked_at": checked_at,
                "cached": True,
            }

        reason_messages = {
            "auth_failed": "OBS WebSocket のパスワードが一致しません。OBS の「ツール → WebSocket サーバー設定」のパスワードを確認してください。",
            "not_running": "OBS に接続できませんでした。OBS が起動していることと、「ツール → WebSocket サーバー設定」で WebSocket サーバーが有効になっていることを確認してください。",
            "timeout": "OBS への接続がタイムアウトしました。OBS が応答しているか、ポート番号を確認してください。",
            "protocol_error": "OBS WebSocket のプロトコルエラーです。OBS Studio 28 以降（WebSocket v5）を使用しているか確認してください。",
        }

        if state == "auth_failed":
            return {
                "ok": False,
                "reason": "auth_failed",
                "message": reason_messages["auth_failed"],
                "port": expected_port,
                "checked_at": checked_at,
                "cached": True,
            }

        if state == "reconnecting":
            last_error = snap.get("last_error") if isinstance(snap.get("last_error"), dict) else None
            category = last_error.get("category") if last_error else None
            if category in reason_messages:
                return {
                    "ok": False,
                    "reason": category,
                    "message": reason_messages[category],
                    "port": expected_port,
                    "checked_at": checked_at,
                    "cached": True,
                }

        return None

    @staticmethod
    def _classify_obs_test_error(exc):
        """OBS 接続テストの例外をユーザー向けの失敗理由へ分類する（秘密情報は含めない）。"""
        msg = str(exc or "")
        msg_lower = msg.lower()
        cause = getattr(exc, "__cause__", None)
        code = getattr(exc, "code", None)

        if code == 4009 or "code=4009" in msg_lower or "authentication" in msg_lower or "認証" in msg:
            return (
                "auth_failed",
                "OBS WebSocket のパスワードが一致しません。OBS の「ツール → WebSocket サーバー設定」のパスワードを確認してください。",
            )
        if isinstance(cause, (socket.timeout, TimeoutError)) or isinstance(exc, (socket.timeout, TimeoutError)) or "タイムアウト" in msg or "timed out" in msg_lower:
            return (
                "timeout",
                "OBS への接続がタイムアウトしました。OBS が応答しているか、ポート番号を確認してください。",
            )
        if (
            isinstance(cause, ConnectionRefusedError)
            or isinstance(exc, ConnectionRefusedError)
            or "接続できません" in msg
            or "connection refused" in msg_lower
            or isinstance(cause, OSError)
            or isinstance(exc, OSError)
        ):
            return (
                "not_running",
                "OBS に接続できませんでした。OBS が起動していることと、「ツール → WebSocket サーバー設定」で WebSocket サーバーが有効になっていることを確認してください。",
            )
        if "ハンドシェイク" in msg or "code=4008" in msg_lower or "code=4007" in msg_lower or "hello" in msg_lower or "identify" in msg_lower:
            return (
                "protocol_error",
                "OBS WebSocket のプロトコルエラーです。OBS Studio 28 以降（WebSocket v5）を使用しているか確認してください。",
            )
        return (
            "connection_error",
            "OBS への接続に失敗しました。OBS の状態と接続設定を確認してください。",
        )

    def do_POST(self):
        if not self._is_valid_loopback_host():
            self.send_json({"error": "Forbidden"}, 403)
            return

        parsed = urllib.parse.urlparse(self.path)
        query = urllib.parse.parse_qs(parsed.query)
        unquoted_path = urllib.parse.unquote(parsed.path)
        # ボディ読み込みの堅牢化 (Issue #86): Content-Length の防御的パース、上限、
        # 読み込みタイムアウト。不正な入力でハンドラスレッドを落とさない。
        raw_length = self.headers.get("Content-Length", "")
        try:
            content_length = int(raw_length) if raw_length else 0
        except (TypeError, ValueError):
            content_length = -1
        if content_length < 0:
            self.send_json({"error": "Invalid Content-Length"}, 400)
            return

        # 越境 Origin（トークンなし）および Origin: null からの全 POST を構造的に遮断 (Issue #108 D(1))
        if self._is_null_origin() or self._is_cross_origin_without_token():
            self.close_connection = True
            self.send_json({"error": "Forbidden"}, 403)
            return

        # PNGTuber 画像アップロード (バイナリ / multipart 対応、UTF-8 JSON パースの前に処理)
        if unquoted_path.startswith("/api/pngtuber/image/"):
            if self._is_null_origin():
                self.close_connection = True
                self.send_json({"error": "Forbidden"}, 403)
                return
            if not _PNGTUBER_ENABLED:
                self.close_connection = True
                self.send_json({"error": "Not Found"}, 404)
                return
            if not self._can_write():
                self.close_connection = True
                self.send_json({"error": "unauthorized: API token required"}, 401)
                return
            slot = unquoted_path[len("/api/pngtuber/image/"):]
            if slot not in _PNGTUBER_IMAGE_SLOTS:
                self.close_connection = True
                self.send_json({"error": f"Invalid image slot: {slot}"}, 400)
                return
            if content_length == 0:
                self.send_json({"error": "Empty request body"}, 400)
                return
            if content_length > _MAX_PNGTUBER_IMAGE_BYTES + 65536:
                self.close_connection = True
                self.send_json({"error": "Image file too large"}, 413)
                return
            try:
                self.connection.settimeout(self.POST_READ_TIMEOUT)
                raw_body = self.rfile.read(content_length)
            except Exception:
                self.close_connection = True
                self.send_json({"error": "Failed to read request body"}, 400)
                return
            content_type = (self.headers.get("Content-Type") or "").strip()
            try:
                if content_type.lower().startswith("multipart/form-data"):
                    filename, img_bytes = _parse_multipart_file_upload(content_type, raw_body)
                else:
                    filename = (
                        (query.get("filename", [""])[0] or "").strip()
                        or (self.headers.get("X-Filename") or "").strip()
                    )
                    img_bytes = raw_body
                raw_query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
                if "avatar" in raw_query:
                    upload_avatar = (raw_query["avatar"][0] or "").strip()
                    if not upload_avatar:
                        raise ValueError("avatar must not be empty")
                else:
                    upload_avatar = None
                saved = _save_pngtuber_image_upload(
                    slot, filename, img_bytes, avatar=upload_avatar
                )
            except ValueError as exc:
                self.send_json({"error": str(exc)}, 400)
                return
            except OSError:
                self.send_json({"error": "Failed to save image"}, 500)
                return
            self.send_json({
                "status": "uploaded",
                "slot": saved["slot"],
                "filename": saved["filename"],
                "path": saved["path"],
                "config": _get_pngtuber_client_config(avatar=upload_avatar),
            })
            return

        # ChatCanvas 焼き込み済み共有画像アップロード (バイナリ PNG/JPEG、JSON パース・MAX_POST_BODY チェック前に処理)
        if parsed.path == "/api/chatcanvas/share":
            if self._is_null_origin() or self._is_cross_origin_without_token():
                self.close_connection = True
                self.send_json({"error": "Forbidden"}, 403)
                return
            if not _CHATCANVAS_ENABLED:
                self.close_connection = True
                self.send_json({"error": "Not Found"}, 404)
                return
            if not self._can_write():
                self.close_connection = True
                self.send_json({"error": "unauthorized: API token required"}, 401)
                return
            if content_length == 0:
                self.send_json({"error": "Empty request body"}, 400)
                return
            if content_length > _MAX_CHATCANVAS_IMAGE_BYTES:
                self.close_connection = True
                self.send_json({"error": "Image file too large"}, 413)
                return
            req_content_type = (self.headers.get("Content-Type") or "").strip().lower()
            req_media_type = req_content_type.split(";", 1)[0].strip()
            if req_media_type not in ("image/png", "image/jpeg"):
                self.close_connection = True
                self.send_json({"error": "Content-Type must be image/png or image/jpeg"}, 415)
                return
            try:
                self.connection.settimeout(self.POST_READ_TIMEOUT)
                raw_body = self.rfile.read(content_length)
            except Exception:
                self.close_connection = True
                self.send_json({"error": "Failed to read request body"}, 400)
                return
            if len(raw_body) != content_length:
                self.close_connection = True
                self.send_json({"error": "Incomplete request body"}, 400)
                return
            try:
                state = _share_chatcanvas_image(raw_body, req_media_type)
            except ValueError as exc:
                if _ChatCanvasImageTooLargeError is not None and isinstance(exc, _ChatCanvasImageTooLargeError):
                    self.close_connection = True
                    self.send_json({"error": str(exc)}, 413)
                    return
                self.send_json({"error": str(exc)}, 400)
                return
            self.send_json({
                "status": "shared",
                "state": state,
            })
            return

        # JSON エンドポイントの Content-Type 検証 (Issue #49):
        # プリフライトなしの単純リクエスト CSRF (text/plain, form-urlencoded 等) を拒否する。
        req_content_type = (self.headers.get("Content-Type") or "").strip().lower()
        req_media_type = req_content_type.split(";", 1)[0].strip()
        if req_media_type != "application/json":
            self.send_json({"error": "Content-Type must be application/json"}, 415)
            return

        if content_length > self.MAX_POST_BODY:
            self.close_connection = True
            self.send_json({"error": "Request body too large"}, 413)
            return
        body_text = "{}"
        if content_length > 0:
            try:
                self.connection.settimeout(self.POST_READ_TIMEOUT)
                body_text = self.rfile.read(content_length).decode("utf-8")
            except Exception:
                self.close_connection = True
                self.send_json({"error": "Failed to read request body"}, 400)
                return
        json_valid = True
        try:
            req_data = json.loads(body_text)
        except Exception:
            req_data = {}
            json_valid = False

        # 0-SHUTDOWN. 認証付きサーバー終了 API (Issue #156):
        #   Windows (pythonw.exe) では SIGTERM による安全終了ができないため、
        #   localhost 発信かつ有効な X-Widget-Token を持つリクエストに限定して
        #   非同期でサーバーを安全停止する。ボディは空または {} を許容する。
        #   Origin ヘッダが付与されている場合は、トークン有無に関わらず
        #   同一オリジン以外（null・越境・多値ヘッダ混入を含む）を 403 で拒否する。
        if parsed.path == "/api/server/shutdown":
            if not self._require_local_privileged_post():
                return
            shutdown_cb = getattr(self.server, "request_shutdown", None)
            if not callable(shutdown_cb):
                self.close_connection = True
                self.send_json({"error": "Shutdown handler unavailable"}, 503)
                return
            try:
                shutdown_thread = threading.Thread(
                    target=shutdown_cb, name="server-shutdown", daemon=True
                )
            except Exception:
                self.close_connection = True
                self.send_json({"error": "Failed to schedule shutdown"}, 500)
                return
            self.close_connection = True
            self.send_json({"status": "shutting_down"}, 200)
            try:
                self.wfile.flush()
            except OSError:
                pass
            try:
                shutdown_thread.start()
            except Exception:
                pass
            return

        # 0-DATA-MIGRATION. 旧 data/ 手動パス検証プレビュー & 承認制取り込み API (Issue #231 Phase 1):
        #   shutdown と同一の 3 重認可ガード (localhost 限定 + 多値 Origin 全件同一 + 有効 X-Widget-Token)。
        if parsed.path == "/api/data-migration/preview":
            if not self._require_local_privileged_post():
                return
            if not _DATA_MIGRATION_ENABLED or validate_and_resolve_manual_source_path is None:
                self.send_json({"error": "Not Found"}, 404)
                return
            if not json_valid or not isinstance(req_data, dict):
                self.send_json({"error": "Invalid JSON body"}, 400)
                return
            raw_path = req_data.get("path")
            try:
                resolved_src = validate_and_resolve_manual_source_path(
                    raw_path,
                    target_data_dir=DATA_DIR,
                )
                candidate = inspect_data_dir_candidate(resolved_src)
            except DataMigrationError as exc:
                self.send_json({"error": str(exc), "code": exc.code}, exc.status_code)
                return
            has_existing = target_has_existing_user_data(DATA_DIR)
            self.send_json({
                "status": "ok",
                "can_import": (not has_existing) and (not candidate.get("config_corrupt")),
                "target_has_existing_data": has_existing,
                "candidate": candidate,
            })
            return

        if parsed.path == "/api/data-migration/import":
            if not self._require_local_privileged_post():
                return
            if not _DATA_MIGRATION_ENABLED or import_legacy_data_dir is None:
                self.send_json({"error": "Not Found"}, 404)
                return
            if not json_valid or not isinstance(req_data, dict):
                self.send_json({"error": "Invalid JSON body"}, 400)
                return
            raw_source = req_data.get("source_path")
            try:
                result = import_legacy_data_dir(
                    raw_source,
                    base_dir=BASE_DIR,
                    target_data_dir=DATA_DIR,
                )
            except DataMigrationError as exc:
                self.send_json({"error": str(exc), "code": exc.code}, exc.status_code)
                return
            except OSError as exc:
                print(
                    f"[data-migration] import failed: {type(exc).__name__}",
                    file=sys.stderr,
                )
                self.send_json(
                    {"error": "データ移行中にファイル操作エラーが発生しました。", "code": "io_error"},
                    500,
                )
                return
            self._invalidate_caches_after_data_migration()
            self.send_json(result, 200)
            return

        # 0-UPDATER. 自己アップデート実行・ロールバック API (Issue #231 Phase 2):
        #   shutdown / data-migration と同一の 3 重認可ガード
        #   (localhost 限定 + 多値 Origin 全件同一 + 有効 X-Widget-Token)。
        if parsed.path == "/api/updater/apply":
            if not self._require_local_privileged_post():
                return
            if not _UPDATER_ENABLED or prepare_and_launch_update is None:
                self.close_connection = True
                self.send_json({"error": "Not Found"}, 404)
                return
            if not json_valid or not isinstance(req_data, dict):
                self.close_connection = True
                self.send_json({"error": "Invalid JSON body"}, 400)
                return
            try:
                validate_no_arbitrary_url_keys(req_data)
            except UpdaterError as exc:
                self.close_connection = True
                self.send_json(exc.to_dict(), exc.status_code)
                return
            if not SELF_UPDATE_SUPPORTED:
                self.close_connection = True
                self.send_json(
                    {
                        "error": "この実行環境では自己更新は無効化されています。",
                        "code": SELF_UPDATE_DISABLED_REASON or "self_update_disabled",
                        "transient": False,
                    },
                    409,
                )
                return
            shutdown_cb = getattr(self.server, "request_shutdown", None)
            if not callable(shutdown_cb):
                self.close_connection = True
                self.send_json({"error": "Shutdown handler unavailable"}, 503)
                return
            raw_target = req_data.get("target_version")
            target_version = None
            if raw_target is not None:
                if not isinstance(raw_target, str):
                    self.close_connection = True
                    self.send_json({"error": "target_version must be a string", "code": "invalid_version"}, 400)
                    return
                cleaned_target = raw_target.strip()
                if not cleaned_target:
                    self.close_connection = True
                    self.send_json({"error": "target_version must not be empty", "code": "invalid_version"}, 400)
                    return
                target_version = cleaned_target
            server_port = (
                PORT
                if getattr(self.server, "is_tls_server", False)
                else (getattr(self.server, "server_port", None) or PORT)
            )
            try:
                accepted = prepare_and_launch_update(
                    port=server_port,
                    base_dir=BASE_DIR,
                    data_dir=DATA_DIR,
                    target_version=target_version,
                )
            except UpdaterError as exc:
                self.close_connection = True
                self.send_json(exc.to_dict(), exc.status_code)
                return
            except Exception as exc:
                print(
                    f"[updater] apply failed: {type(exc).__name__}",
                    file=sys.stderr,
                )
                self.close_connection = True
                self.send_json(
                    {"error": "アップデートの準備中に予期しないエラーが発生しました。", "code": "updater_error"},
                    500,
                )
                return

            def _delayed_shutdown():
                time.sleep(0.08)
                try:
                    shutdown_cb()
                except Exception:
                    pass

            self.close_connection = True
            self.send_json(accepted, 202)
            try:
                self.wfile.flush()
            except OSError:
                pass
            try:
                threading.Thread(target=_delayed_shutdown, name="updater-shutdown", daemon=True).start()
            except Exception:
                pass
            return

        if parsed.path == "/api/updater/rollback":
            if not self._require_local_privileged_post():
                return
            if not _UPDATER_ENABLED or prepare_and_launch_rollback is None:
                self.close_connection = True
                self.send_json({"error": "Not Found"}, 404)
                return
            if not json_valid or not isinstance(req_data, dict):
                self.close_connection = True
                self.send_json({"error": "Invalid JSON body"}, 400)
                return
            if not SELF_UPDATE_SUPPORTED:
                self.close_connection = True
                self.send_json(
                    {
                        "error": "この実行環境では自己更新・ロールバックは無効化されています。",
                        "code": SELF_UPDATE_DISABLED_REASON or "self_update_disabled",
                        "transient": False,
                    },
                    409,
                )
                return
            shutdown_cb = getattr(self.server, "request_shutdown", None)
            if not callable(shutdown_cb):
                self.close_connection = True
                self.send_json({"error": "Shutdown handler unavailable"}, 503)
                return
            raw_backup_id = req_data.get("backup_id")
            backup_id = None
            if raw_backup_id is not None:
                if not isinstance(raw_backup_id, str):
                    self.close_connection = True
                    self.send_json({"error": "backup_id must be a string", "code": "invalid_backup_id"}, 400)
                    return
                cleaned_id = raw_backup_id.strip()
                if not cleaned_id:
                    self.close_connection = True
                    self.send_json({"error": "backup_id must not be empty", "code": "invalid_backup_id"}, 400)
                    return
                backup_id = cleaned_id
            server_port = (
                PORT
                if getattr(self.server, "is_tls_server", False)
                else (getattr(self.server, "server_port", None) or PORT)
            )
            try:
                accepted = prepare_and_launch_rollback(
                    port=server_port,
                    backup_id=backup_id,
                    base_dir=BASE_DIR,
                    data_dir=DATA_DIR,
                )
            except UpdaterError as exc:
                self.close_connection = True
                self.send_json(exc.to_dict(), exc.status_code)
                return
            except Exception as exc:
                print(
                    f"[updater] rollback failed: {type(exc).__name__}",
                    file=sys.stderr,
                )
                self.close_connection = True
                self.send_json(
                    {"error": "ロールバックの準備中に予期しないエラーが発生しました。", "code": "updater_error"},
                    500,
                )
                return

            def _delayed_rb_shutdown():
                time.sleep(0.08)
                try:
                    shutdown_cb()
                except Exception:
                    pass

            self.close_connection = True
            self.send_json(accepted, 202)
            try:
                self.wfile.flush()
            except OSError:
                pass
            try:
                threading.Thread(target=_delayed_rb_shutdown, name="updater-rb-shutdown", daemon=True).start()
            except Exception:
                pass
            return

        # 0-OBS. OBS WebSocket 接続テスト API (Issue #154):
        #   localhost または有効な API トークンのみ許可。LAN 未認証や不正 Origin は 403。
        if parsed.path == "/api/obs/test":
            if self._is_null_origin() or self._is_cross_origin_without_token() or not self._can_write():
                self.send_json({"error": "Forbidden"}, 403)
                return
            if not json_valid or not isinstance(req_data, dict):
                self.send_json({"error": "Invalid JSON body"}, 400)
                return
            self._handle_obs_test(req_data)
            return

        # 0-OBS-HUB. OBS WebSocket Hub 手動再接続 API (Issue #192 Phase 1):
        #   localhost または有効な API トークンのみ許可。LAN 未認証や不正/多値/null Origin は 403（副作用なし）。
        if parsed.path == "/api/obs/hub/reconnect":
            if not self._require_obs_hub_access():
                return
            if not _OBS_HUB_ENABLED or _request_obs_hub_reconnect is None:
                self.send_json({"ok": False, "error": "OBS Hub is unavailable"}, 503)
                return
            res = _request_obs_hub_reconnect(reason="api_reconnect")
            self.send_json(res)
            return

        # 0-OBS-HUB-CMD. OBS WebSocket Hub コマンド API (Issue #194 Phase 2a):
        #   ホワイトリスト完全一致・厳密入力検証・統一エラー応答（副作用なし拒否）。
        if parsed.path == "/api/obs/hub/command":
            if not self._require_obs_hub_access(close_on_reject=True):
                return
            cur_epoch = 0
            if _OBS_HUB_ENABLED and _get_obs_hub_snapshot is not None:
                try:
                    snap = _get_obs_hub_snapshot()
                    if isinstance(snap, dict) and isinstance(snap.get("epoch"), int):
                        cur_epoch = snap["epoch"]
                except Exception:
                    cur_epoch = 0

            def _hub_err(category, retryable=False, obs_code=None, message=None):
                if _make_hub_error is not None:
                    return _make_hub_error(
                        category,
                        retryable=retryable,
                        obs_code=obs_code,
                        message=message,
                    )
                return {
                    "category": category,
                    "retryable": bool(retryable),
                    "obs_code": obs_code,
                    "close_code": None,
                    "message": message or category,
                }

            if not json_valid or not isinstance(req_data, dict):
                self.send_json(
                    {
                        "ok": False,
                        "epoch": cur_epoch,
                        "error": _hub_err(
                            "invalid_request",
                            retryable=False,
                            message="リクエストボディは有効な JSON オブジェクトである必要があります。",
                        ),
                    },
                    400,
                )
                return

            raw_type = req_data.get("request_type")
            if not isinstance(raw_type, str) or not raw_type.strip():
                self.send_json(
                    {
                        "ok": False,
                        "epoch": cur_epoch,
                        "error": _hub_err(
                            "invalid_request",
                            retryable=False,
                            message="request_type は空でない文字列で指定してください。",
                        ),
                    },
                    400,
                )
                return
            req_type = raw_type.strip()
            if req_type not in _ALLOWED_HUB_COMMANDS:
                self.close_connection = True
                self.send_json(
                    {
                        "ok": False,
                        "epoch": cur_epoch,
                        "error": _hub_err("forbidden_command", retryable=False),
                    },
                    403,
                )
                return

            if "request_data" in req_data:
                cmd_data = req_data["request_data"]
                if not isinstance(cmd_data, dict):
                    self.send_json(
                        {
                            "ok": False,
                            "epoch": cur_epoch,
                            "error": _hub_err(
                                "invalid_request",
                                retryable=False,
                                message="request_data は JSON オブジェクトで指定してください。",
                            ),
                        },
                        400,
                    )
                    return
            else:
                cmd_data = {}

            timeout_ms = _DEFAULT_HUB_COMMAND_TIMEOUT_MS
            if "timeout_ms" in req_data:
                raw_timeout = req_data["timeout_ms"]
                if (
                    isinstance(raw_timeout, bool)
                    or not isinstance(raw_timeout, (int, float))
                    or not math.isfinite(raw_timeout)
                ):
                    self.send_json(
                        {
                            "ok": False,
                            "epoch": cur_epoch,
                            "error": _hub_err(
                                "invalid_request",
                                retryable=False,
                                message="timeout_ms は有限な数値で指定してください。",
                            ),
                        },
                        400,
                    )
                    return
                timeout_ms = max(
                    _MIN_HUB_COMMAND_TIMEOUT_MS,
                    min(_MAX_HUB_COMMAND_TIMEOUT_MS, float(raw_timeout)),
                )

            if not _OBS_HUB_ENABLED or _send_obs_hub_command is None:
                self.send_json(
                    {
                        "ok": False,
                        "epoch": cur_epoch,
                        "error": _hub_err("hub_disconnected", retryable=True),
                    },
                    503,
                )
                return

            try:
                cmd_epoch, cmd_result = _send_obs_hub_command(
                    req_type,
                    cmd_data,
                    timeout=timeout_ms / 1000.0,
                )
                self.send_json({"ok": True, "epoch": cmd_epoch, "data": cmd_result}, 200)
            except _ObsHubCommandError as exc:
                err_epoch = exc.epoch if isinstance(getattr(exc, "epoch", None), int) else cur_epoch
                cat = exc.category
                if cat == "invalid_request":
                    status_code = 400
                elif cat == "forbidden_command":
                    self.close_connection = True
                    status_code = 403
                elif cat == "timeout":
                    status_code = 504
                elif cat in ("obs_transient", "obs_permanent"):
                    status_code = 200
                else:
                    status_code = 503
                self.send_json(
                    {"ok": False, "epoch": err_epoch, "error": exc.error_info},
                    status_code,
                )
            except Exception:
                self.send_json(
                    {
                        "ok": False,
                        "epoch": cur_epoch,
                        "error": _hub_err("hub_disconnected", retryable=True),
                    },
                    503,
                )
            return

        # 0-OBS-HUB-BATCH. OBS WebSocket Hub バッチ API (Issue #208 Phase 2c-Public):
        #   全要素ホワイトリスト検証・件数上限・halt_on_failure 対応（副作用ゼロ拒否）。
        if parsed.path == "/api/obs/hub/batch":
            self._handle_obs_hub_batch(json_valid, req_data)
            return

        # 0-OBS-SCREENSHOT. OBS 単発スクリーンショット API (Issue #208 Phase 2c-Public):
        #   Hub 汎用キュー非占有の独立接続・サイズ/品質上限クランプ・同時実行制限。
        if parsed.path == "/api/obs/screenshot":
            self._handle_obs_screenshot(json_valid, req_data)
            return

        # 0-EXT. 外部連携の認証情報保存・疎通確認 API (Issue #155):
        #   localhost または有効な API トークン＋同一オリジンのみ許可。LAN 未認証・越境 Origin・Origin: null は 403。
        if parsed.path in (
            "/api/twitch/connection-test",
            "/api/twitcasting/connection-test",
            "/api/youtube/live/client-secret",
            "/api/youtube/live/connection-test",
        ):
            if self._is_null_origin() or self._is_cross_origin_without_token() or not self._can_write():
                self.send_json({"error": "Forbidden"}, 403)
                return
            if not json_valid or not isinstance(req_data, dict):
                self.send_json({"error": "Invalid JSON body"}, 400)
                return
            if parsed.path == "/api/twitch/connection-test":
                self.send_json(test_twitch_connection())
                return
            if parsed.path == "/api/twitcasting/connection-test":
                if not _TWITCASTING_ENABLED or _tc_test_connection is None:
                    self.send_json({"error": "Not Found"}, 404)
                    return
                self.send_json(_tc_test_connection())
                return
            if parsed.path == "/api/youtube/live/client-secret":
                if not _YOUTUBE_LIVE_API_ENABLED or _yt_save_client_secret is None:
                    self.send_json({"error": "Not Found"}, 404)
                    return
                try:
                    raw_json = req_data.get("raw_json")
                    if raw_json is not None:
                        live_status = _yt_save_client_secret(raw_json=raw_json)
                    elif "client_id" in req_data or "client_secret" in req_data:
                        live_status = _yt_save_client_secret(
                            client_id=req_data.get("client_id"),
                            client_secret=req_data.get("client_secret"),
                            client_type=req_data.get("client_type", "web"),
                        )
                    else:
                        self.send_json(
                            {"error": "raw_json または client_id / client_secret を指定してください。"},
                            400,
                        )
                        return
                    self.send_json({"status": "saved", "live_status": live_status})
                except Exception as exc:
                    self._send_youtube_live_api_error(exc)
                return
            if parsed.path == "/api/youtube/live/connection-test":
                if not _YOUTUBE_LIVE_API_ENABLED or _yt_test_connection is None:
                    self.send_json({"error": "Not Found"}, 404)
                    return
                self.send_json(_yt_test_connection())
                return

        # 0. 状態変更 POST の認証 (Issue #46 / #58 / #49)。
        #    Origin: null は拒否し、localhost 発信か有効なトークンが必須。
        #    対象外: /api/translate (無状態の計算のみで状態変更を伴わない)
        #    例外 (Issue #136): /api/twitch/save-config の Implicit フロー保存は、
        #    有効な oauth_state (サーバー発行・単回・10分) の提示をもって認可済み
        #    とみなす。コールバックページは LAN 上のブラウザでも動くため API
        #    トークンを持てず、code フローのコールバック (GET + state) と同等の
        #    担保に揃える。照合に成功した場合はここで消費し、後段の再照合を避ける。
        state_changing_paths = (
            "/api/launcher/action",
            "/api/twitch/save-config",
            "/api/twitch/set-category",
            "/api/twitch/set-title",
            "/api/twitch/eventsub/subscribe",
            "/api/youtube/reconnect",
            "/api/youtube/test",
            "/api/youtube/live/stream",
            "/api/youtube/live/broadcast",
            "/api/twitcasting/reconnect",
            "/api/twitcasting/test",
            "/api/subtitle/lang",
            "/api/avatar-layouts",
            "/api/cubase-bridge/event",
            "/api/cubase-bridge/clear",
            "/api/chatcanvas/unshare",
            "/api/pngtuber/config",
            "/api/pngtuber/mic-assignment",
            "/api/voicevox/tts",
            "/api/voicevox/synthesis",
            "/api/feed-log",
            "/api/voice-command/config",
            "/api/voice-command/utterance",
            "/api/voice-command/test",
            "/api/away-state",
            "/api/tts/state",
            "/api/comment-viewer/users/visit",
            "/api/comment-viewer/users/update",
            "/api/comment-viewer/users/delete",
            "/api/comment-viewer/status",
            "/api/comment-viewer/command",
            "/api/stream-prep/config",
            "/api/stream-prep/apply",
            "/api/stream-prep/pinned-comment/send",
        )
        if parsed.path in state_changing_paths and self._is_null_origin():
            self.send_json({"error": "Forbidden"}, 403)
            return
        oauth_state_ok = False
        if parsed.path == "/api/twitch/save-config" and isinstance(req_data, dict) and "oauth_state" in req_data:
            if _consume_oauth_state(str(req_data.get("oauth_state") or "")):
                oauth_state_ok = True
                req_data.pop("oauth_state", None)
        if parsed.path in state_changing_paths and not self._can_write() and not oauth_state_ok:
            self.send_json({"error": "unauthorized: API token required"}, 401)
            return

        if (
            parsed.path.startswith("/api/youtube/live/")
            or parsed.path.startswith("/api/stream-prep/")
            or parsed.path in ("/api/twitch/set-category", "/api/twitch/set-title")
        ) and not self._require_strict_write_access():
            return

        if parsed.path in (
            "/api/feed-log",
            "/api/twitch/save-config",
            "/api/twitch/set-category",
            "/api/twitch/set-title",
            "/api/twitch/eventsub/subscribe",
            "/api/translate",
            "/api/subtitle/lang",
            "/api/youtube/reconnect",
            "/api/youtube/test",
            "/api/youtube/live/stream",
            "/api/youtube/live/broadcast",
            "/api/twitcasting/reconnect",
            "/api/twitcasting/test",
            "/api/launcher/action",
            "/api/voicevox/tts",
            "/api/voicevox/synthesis",
            "/api/voice-command/config",
            "/api/voice-command/utterance",
            "/api/voice-command/test",
            "/api/away-state",
            "/api/tts/state",
            "/api/comment-viewer/users/visit",
            "/api/comment-viewer/users/update",
            "/api/comment-viewer/users/delete",
            "/api/comment-viewer/status",
            "/api/comment-viewer/command",
            "/api/stream-prep/config",
            "/api/stream-prep/apply",
            "/api/stream-prep/pinned-comment/send",
        ) and (not json_valid or not isinstance(req_data, dict)):
            self.send_json({"error": "Invalid JSON body"}, 400)
            return

        # 0.35 離席状態の単一更新窓口 (Issue #75)
        if parsed.path == "/api/comment-viewer/status":
            validated = {}
            for k in ("irc", "eventsub", "voicevox", "translate"):
                if k in req_data:
                    val = req_data[k]
                    if not isinstance(val, str) or val.strip() not in _VALID_VIEWER_STATUS_VALUES:
                        self.send_json({"error": f"invalid status value for {k}"}, 400)
                        return
                    validated[k] = val.strip()
            if "scope_warning" in req_data:
                if not isinstance(req_data["scope_warning"], bool):
                    self.send_json({"error": "scope_warning must be a boolean"}, 400)
                    return
                validated["scope_warning"] = req_data["scope_warning"]
            with _comment_viewer_status_lock:
                _comment_viewer_status.update(validated)
                _comment_viewer_status["updated_at"] = time.time()
            self.send_json({"ok": True})
            return

        if parsed.path == "/api/comment-viewer/command":
            cmd_type = req_data.get("type")
            if cmd_type not in ("test_trigger", "clear_feed"):
                self.send_json({"error": "invalid command type"}, 400)
                return
            test_kind = str(req_data.get("testKind") or "").strip()[:64]
            if cmd_type == "test_trigger" and not test_kind:
                self.send_json({"error": "testKind is required"}, 400)
                return
            global _viewer_command_seq
            with _comment_viewer_status_lock:
                _viewer_command_seq += 1
                _viewer_commands.append({"seq": _viewer_command_seq, "type": cmd_type, "testKind": test_kind})
                if len(_viewer_commands) > 32:
                    del _viewer_commands[:-32]
            self.send_json({"ok": True, "seq": _viewer_command_seq})
            return

        if parsed.path == "/api/comment-viewer/users/visit":
            if not _COMMENT_VIEWER_USERS_ENABLED or record_comment_viewer_visit is None:
                self.send_json({"error": "comment_viewer_users is not available"}, 404)
                return
            try:
                entry, deduplicated = record_comment_viewer_visit(
                    platform=req_data.get("platform"),
                    user_id=req_data.get("user_id"),
                    display_name=req_data.get("display_name", ""),
                    message_id=req_data.get("message_id", ""),
                )
            except ValueError as e:
                self.send_json({"error": str(e)}, 400)
                return
            self.send_json({"ok": True, "user": entry, "deduplicated": deduplicated})
            return

        if parsed.path == "/api/comment-viewer/users/update":
            if not _COMMENT_VIEWER_USERS_ENABLED or upsert_comment_viewer_user is None:
                self.send_json({"error": "comment_viewer_users is not available"}, 404)
                return
            try:
                entry = upsert_comment_viewer_user(
                    platform=req_data.get("platform"),
                    user_id=req_data.get("user_id"),
                    call_name=req_data.get("call_name"),
                    memo=req_data.get("memo"),
                    display_name=req_data.get("display_name"),
                )
            except ValueError as e:
                self.send_json({"error": str(e)}, 400)
                return
            global _viewer_users_seq
            with _comment_viewer_status_lock:
                _viewer_users_seq += 1
            self.send_json({"ok": True, "user": entry})
            return

        if parsed.path == "/api/comment-viewer/users/delete":
            if not _COMMENT_VIEWER_USERS_ENABLED or delete_comment_viewer_user is None:
                self.send_json({"error": "comment_viewer_users is not available"}, 404)
                return
            try:
                deleted = delete_comment_viewer_user(
                    platform=req_data.get("platform"),
                    user_id=req_data.get("user_id"),
                )
            except ValueError as e:
                self.send_json({"error": str(e)}, 400)
                return
            if deleted:
                with _comment_viewer_status_lock:
                    _viewer_users_seq += 1
            self.send_json({"ok": True, "deleted": deleted})
            return

        if parsed.path == "/api/away-state":
            if not _AWAY_STATE_ENABLED:
                self.send_json({"error": "Not Found"}, 404)
                return
            active = req_data.get("active")
            if not isinstance(active, bool):
                self.send_json({"error": "active must be a boolean"}, 400)
                return
            if "source" in req_data:
                source = req_data.get("source")
                if not isinstance(source, str) or not source.strip():
                    self.send_json({"error": "source must be a non-empty string"}, 400)
                    return
            else:
                source = "api"
            reason = req_data.get("reason", "")
            if reason is None:
                reason = ""
            elif not isinstance(reason, str):
                self.send_json({"error": "reason must be a string"}, 400)
                return
            try:
                updated = _set_away_state(active, source=source, reason=reason)
            except ValueError as e:
                self.send_json({"error": str(e)}, 400)
                return
            self.send_json(updated)
            return

        # 0.36 TTS 読み上げ状態の更新 (Issue #81)
        if parsed.path == "/api/tts/state":
            if not _TTS_STATE_ENABLED or _update_tts_state is None:
                self.send_json({"error": "Not Found"}, 404)
                return
            if "client_id" not in req_data:
                self.send_json({"error": "client_id is required"}, 400)
                return
            if "speaking" not in req_data:
                self.send_json({"error": "speaking is required"}, 400)
                return
            client_id = req_data.get("client_id")
            speaking = req_data.get("speaking")
            queue_len = req_data.get("queue_len") if "queue_len" in req_data else 0
            seq = req_data.get("seq") if "seq" in req_data else 0
            try:
                updated = _update_tts_state(
                    client_id=client_id,
                    speaking=speaking,
                    queue_len=queue_len,
                    seq=seq,
                )
            except ValueError as e:
                self.send_json({"error": str(e)}, 400)
                return
            self.send_json(updated)
            return

        # 0.4 VoiceCommand: 設定保存・確定発話受付・テスト実行
        if parsed.path == "/api/voice-command/config":
            if not _VOICE_COMMAND_ENABLED:
                self.send_json({"error": "Not Found"}, 404)
                return
            try:
                saved = _save_voice_command_config(req_data)
            except ValueError as e:
                self.send_json({"error": str(e)}, 400)
                return
            if _SUBTITLE_MUTE_LINK_ENABLED and callable(_reconfigure_subtitle_mute_link):
                try:
                    _reconfigure_subtitle_mute_link()
                except Exception as e:
                    print(
                        f"[handler] 警告: subtitle_mute_link の再構成に失敗しました: {e}",
                        file=sys.stderr,
                    )
            self.send_json({"ok": True, "config": saved})
            return

        if parsed.path in ("/api/voice-command/utterance", "/api/voice-command/test"):
            if not _VOICE_COMMAND_ENABLED:
                self.send_json({"error": "Not Found"}, 404)
                return
            text = req_data.get("text")
            if not isinstance(text, str):
                self.send_json({"error": "text must be a string"}, 400)
                return
            is_test = parsed.path == "/api/voice-command/test"
            self.send_json(_process_voice_command_utterance(text, is_test=is_test))
            return

        # 0.5 コメント・アラート履歴の追記 (UC-09)。単一レコード dict か
        #     {"records": [...]} のバッチを受け付け、記録できた件数を返す。
        if parsed.path == "/api/feed-log":
            records = req_data.get("records")
            if not isinstance(records, list):
                records = [req_data]
            self.send_json({"recorded": feed_log_record_events(records)})
            return

        # CubaseBridge: 受け口からのイベント取り込み (任意モジュール)
        if parsed.path == "/api/cubase-bridge/event":
            if not _CUBASE_BRIDGE_ENABLED:
                self.send_json({"error": "Not Found"}, 404)
                return
            if not json_valid or not isinstance(req_data, dict):
                self.send_json({"error": "Invalid JSON body"}, 400)
                return
            accepted = _ingest_cubase_event(req_data)
            self.send_json({"accepted": bool(accepted)})
            return

        # CubaseBridge: 画面表示のみをクリア (任意モジュール、clear_display 未定義時は 404)
        if parsed.path == "/api/cubase-bridge/clear":
            if not _CUBASE_BRIDGE_ENABLED or _clear_cubase_display is None:
                self.send_json({"error": "Not Found"}, 404)
                return
            result = _clear_cubase_display()
            if isinstance(result, dict):
                self.send_json(result)
            else:
                self.send_json({"ok": True})
            return

        # ChatCanvas: 共有解除 (インメモリ画像を破棄し active=False へ戻す)
        if parsed.path == "/api/chatcanvas/unshare":
            if not _CHATCANVAS_ENABLED:
                self.send_json({"error": "Not Found"}, 404)
                return
            state = _unshare_chatcanvas_image()
            self.send_json({
                "status": "unshared",
                "state": state,
            })
            return

        # PNGTuber: 設定のマージ保存（対象外のアバター・未知キーは保持）
        if parsed.path == "/api/pngtuber/config":
            if not _PNGTUBER_ENABLED:
                self.send_json({"error": "Not Found"}, 404)
                return
            if not json_valid or not isinstance(req_data, dict):
                self.send_json({"error": "Invalid JSON body"}, 400)
                return
            if "avatar" in req_data:
                avatar_raw = req_data.pop("avatar")
                if avatar_raw is None:
                    save_avatar = None
                elif not isinstance(avatar_raw, str):
                    self.send_json({"error": "avatar must be a string"}, 400)
                    return
                else:
                    save_avatar = avatar_raw.strip()
                    if not save_avatar:
                        self.send_json({"error": "avatar must not be empty"}, 400)
                        return
            else:
                save_avatar = None
            try:
                _save_pngtuber_config(req_data, avatar=save_avatar)
            except ValueError as exc:
                self.send_json({"error": str(exc)}, 400)
                return
            except OSError:
                self.send_json({"error": "Failed to save pngtuber_config.json"}, 500)
                return
            self.send_json({
                "status": "saved",
                "config": _get_pngtuber_client_config(avatar=save_avatar),
            })
            return

        # 1. 設定の保存
        if parsed.path == "/api/twitch/save-config":
            # Implicit フローのコールバックページは oauth_state を付けて送ってくる。
            # 付いている場合は必ず照合し、設定としては保存しない (Issue #92)
            if "oauth_state" in req_data:
                oauth_state = req_data.pop("oauth_state")
                if not _consume_oauth_state(str(oauth_state or "")):
                    self.send_json({"error": "OAuth state mismatch"}, 403)
                    return
            # oauth_state のみで認可された保存 (LAN のコールバックページ経由) は、
            # 検証済み access_token の単独保存に限る (Issue #174)。state は無認証の
            # /api/twitch/auth から誰でも取得できるため、それ以外のキーや検証できない
            # トークンを含む保存は拒否する。認証済み経路の fail-open とは別扱いで、
            # この経路は fail-closed とする。
            oauth_token_check = None
            if oauth_state_ok and not self._can_write():
                extra_keys = [k for k in req_data if k != "access_token"]
                token_candidate = str(req_data.get("access_token") or "")
                if extra_keys or not token_candidate:
                    self.send_json({"error": "oauth_state save accepts access_token only"}, 403)
                    return
                token_check = validate_twitch_token({"access_token": token_candidate})
                if not token_check.get("valid"):
                    log_event("twitch-token.state-save-rejected", {
                        "source": "save_config",
                        "reason": "token_invalid_or_unreachable",
                    })
                    self.send_json({"error": "Access token could not be validated"}, 403)
                    return
                oauth_token_check = token_check
            # チャンネル一致チェック (Issue #99): access_token を含む保存では、
            # 設定済み broadcaster と異なるユーザーの有効なトークンを拒否する
            incoming_token = req_data.get("access_token")
            if incoming_token:
                configured_bid = load_twitch_config().get("broadcaster_id")
                if oauth_token_check is not None:
                    token_user_id = str(oauth_token_check.get("user_id") or "")
                    if configured_bid and token_user_id and token_user_id != str(configured_bid):
                        verdict = "mismatch"
                    else:
                        verdict = None
                else:
                    verdict, token_user_id = _check_token_channel_match(
                        str(incoming_token), configured_bid)
                if verdict == "mismatch":
                    log_event("twitch-token.channel-mismatch", {
                        "source": "save_config",
                        "configured_broadcaster_id": str(configured_bid),
                        "token_user_id": token_user_id,
                    })
                    self.send_json({"error": "Access token belongs to a different Twitch account"}, 403)
                    return
                if verdict == "unreachable":
                    log_event("twitch-token.channel-check-skipped", {
                        "source": "save_config",
                        "reason": "validation_unreachable",
                    })
            disallowed = [k for k in req_data if k not in CLIENT_WRITABLE_CONFIG_KEYS]
            if disallowed:
                self.send_json(
                    {"error": f"保存できない設定キーが含まれています: {', '.join(disallowed)}"},
                    400,
                )
                return
            try:
                req_data = validate_client_obs_config_updates(req_data)
            except ValueError as exc:
                self.send_json({"error": str(exc)}, 400)
                return
            if "youtube_handle" in req_data:
                try:
                    if req_data["youtube_handle"] is None:
                        req_data["youtube_handle"] = ""
                    elif isinstance(req_data["youtube_handle"], str) and not req_data["youtube_handle"].strip():
                        req_data["youtube_handle"] = ""
                    else:
                        req_data["youtube_handle"] = validate_youtube_handle(req_data["youtube_handle"])
                except ValueError as exc:
                    self.send_json({"error": str(exc)}, 400)
                    return
            for cred_key in ("client_id", "client_secret", "twitcasting_client_id", "twitcasting_client_secret"):
                if cred_key in req_data:
                    raw_val = req_data[cred_key]
                    if raw_val is None:
                        req_data[cred_key] = ""
                        continue
                    if not isinstance(raw_val, str):
                        self.send_json({"error": f"{cred_key} は文字列で指定してください"}, 400)
                        return
                    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw_val):
                        self.send_json({"error": f"{cred_key} に制御文字は使用できません"}, 400)
                        return
                    cleaned_val = raw_val.strip()
                    if len(cleaned_val) > 512:
                        self.send_json({"error": f"{cred_key} が長すぎます（512文字以内）"}, 400)
                        return
                    if cleaned_val.upper().startswith("YOUR_"):
                        self.send_json({"error": f"{cred_key} にプレースホルダ値 (YOUR_...) は指定できません"}, 400)
                        return
                    req_data[cred_key] = cleaned_val
            for ph_key in ("access_token", "refresh_token", "obs_password", "broadcaster_id", "channel_name"):
                if ph_key in req_data and isinstance(req_data[ph_key], str):
                    if req_data[ph_key].strip().upper().startswith("YOUR_"):
                        self.send_json({"error": f"{ph_key} にプレースホルダ値 (YOUR_...) は指定できません"}, 400)
                        return
            if "twitcasting_user_id" in req_data:
                try:
                    if req_data["twitcasting_user_id"] is None:
                        req_data["twitcasting_user_id"] = ""
                    else:
                        req_data["twitcasting_user_id"] = _validate_twitcasting_user_id_safe(req_data["twitcasting_user_id"])
                except ValueError as exc:
                    self.send_json({"error": str(exc)}, 400)
                    return
            vs_in = req_data.get("viewer_settings")
            if isinstance(vs_in, dict) and "voicevox_url" in vs_in:
                vv_raw = vs_in["voicevox_url"]
                if vv_raw is None or (isinstance(vv_raw, str) and not vv_raw.strip()):
                    pass
                else:
                    try:
                        vs_in["voicevox_url"] = validate_voicevox_url(vv_raw)
                    except ValueError as exc:
                        self.send_json({"error": str(exc)}, 400)
                        return
            if isinstance(vs_in, dict) and "hide_emote_only" in vs_in:
                if not isinstance(vs_in["hide_emote_only"], bool):
                    self.send_json(
                        {"error": "viewer_settings.hide_emote_only は真偽値 (true / false) で指定してください"},
                        400,
                    )
                    return
            try:
                config = save_twitch_config(
                    req_data,
                    allowed_keys=CLIENT_WRITABLE_CONFIG_KEYS,
                    raise_on_error=True,
                )
            except ConfigCorruptError:
                self._send_config_corrupt_error()
                return
            except ValueError as exc:
                self.send_json({"error": str(exc)}, 400)
                return
            except Exception:
                self.send_json(
                    {"error": "設定ファイルの保存に失敗しました。ディスク容量やアクセス権を確認してください。"},
                    500,
                )
                return
            if isinstance(vs_in, dict):
                global _viewer_settings_seq
                with _comment_viewer_status_lock:
                    _viewer_settings_seq += 1
            if any(k in req_data for k in _TWITCH_CONFIG_VALIDATION_KEYS):
                _invalidate_twitch_status_cache()
            if "obs_ws_port" in req_data or "obs_password" in req_data:
                _invalidate_obs_status_cache()
                if _OBS_HUB_ENABLED and callable(_notify_obs_hub_config_changed):
                    try:
                        _notify_obs_hub_config_changed()
                    except Exception as e:
                        print(
                            f"[handler] 警告: obs_hub の設定変更通知に失敗しました: {e}",
                            file=sys.stderr,
                        )
            b_id = config.get("broadcaster_id")
            if any(k in req_data for k in _TWITCH_CONFIG_VALIDATION_KEYS):
                token_info = (
                    oauth_token_check
                    if oauth_token_check is not None
                    else validate_twitch_token(config)
                )
                if token_info.get("valid") and token_info.get("user_id"):
                    new_b_id = token_info["user_id"]
                    if new_b_id != b_id:
                        b_id = new_b_id
                        save_twitch_config({"broadcaster_id": b_id})
                elif not b_id and config.get("channel_name"):
                    new_b_id = get_broadcaster_id_by_login(config["channel_name"], config)
                    if new_b_id and new_b_id != b_id:
                        b_id = new_b_id
                        save_twitch_config({"broadcaster_id": b_id})
            else:
                token_info = {"skipped": True}

            self.send_json({
                "status": "saved",
                "broadcaster_id": b_id or "",
                "token_info": token_info,
                "viewer_settings": config.get("viewer_settings", DEFAULT_COMMENT_VIEWER_SETTINGS)
            })
            return

        # 2. Twitch 配信カテゴリ・タイトルの変更 (Issue #95: 公開側コア API として常時有効)
        if parsed.path in ("/api/twitch/set-category", "/api/twitch/set-title"):
            raw_preset = req_data.get("preset")
            raw_game_id = req_data.get("game_id")
            raw_title = req_data.get("title")
            update_title = req_data.get("update_title") is True

            preset_key = ""
            if "preset" in req_data and raw_preset is not None:
                if not isinstance(raw_preset, str):
                    self.send_json({"error": "preset は文字列で指定してください。"}, 400)
                    return
                preset_key = raw_preset.strip()

            game_id = ""
            has_game_id_key = "game_id" in req_data and raw_game_id is not None
            if has_game_id_key:
                if not isinstance(raw_game_id, str):
                    self.send_json({"error": "game_id は文字列で指定してください。"}, 400)
                    return
                game_id = raw_game_id.strip()

            title = None
            if "title" in req_data and raw_title is not None:
                if not isinstance(raw_title, str):
                    self.send_json({"error": "title は文字列で指定してください。"}, 400)
                    return
                title = raw_title.strip()

            preset_matched = bool(preset_key and preset_key in CATEGORY_PRESETS)
            if preset_key and not preset_matched and not has_game_id_key:
                self.send_json({"error": "指定された preset が見つかりません。"}, 400)
                return

            if preset_matched:
                preset = CATEGORY_PRESETS[preset_key]
                game_id = str(preset.get("game_id") or "").strip()
                if update_title and not title:
                    default_title = preset.get("default_title")
                    if isinstance(default_title, str):
                        title = default_title.strip()

            if has_game_id_key and not preset_matched and not game_id:
                self.send_json({"error": "game_id は ASCII 数字で指定してください。"}, 400)
                return

            if game_id and not re.fullmatch(r"[0-9]+", game_id):
                self.send_json({"error": "game_id は ASCII 数字で指定してください。"}, 400)
                return

            patch_body = {}
            if game_id:
                patch_body["game_id"] = game_id
            if title is not None and title != "":
                if len(title) > 140:
                    self.send_json({"error": "title は 140 文字以内で指定してください。"}, 400)
                    return
                patch_body["title"] = title

            if not patch_body:
                self.send_json({"error": "game_id または title を指定してください。"}, 400)
                return

            config = load_twitch_config()
            b_id = config.get("broadcaster_id")
            if not b_id and config.get("channel_name"):
                b_id = get_broadcaster_id_by_login(config["channel_name"], config)
                if b_id:
                    config["broadcaster_id"] = b_id
                    save_twitch_config({"broadcaster_id": b_id})

            if not b_id:
                self.send_json({"error": "Twitch設定が未完了です。Client IDとAccess Tokenを保存してください。"}, 400)
                return

            res_data, code = twitch_request(f"channels?broadcaster_id={b_id}", method="PATCH", body=patch_body, config=config)

            if code in (200, 204):
                with _STATUS_VALIDATION_CACHE_LOCK:
                    _STATUS_VALIDATION_CACHE["expires_at"] = 0.0
                config = load_twitch_config()
                c_data, _ = twitch_request(f"channels?broadcaster_id={b_id}", "GET", config=config)
                latest = c_data["data"][0] if (isinstance(c_data, dict) and c_data.get("data")) else None
                if _STREAM_PREP_ENABLED and _record_stream_prep_recent_category is not None:
                    rec_gid = (latest or {}).get("game_id") if isinstance(latest, dict) else ""
                    rec_gname = (latest or {}).get("game_name") if isinstance(latest, dict) else ""
                    rec_gid = str(rec_gid or game_id or "").strip()
                    if rec_gid:
                        try:
                            _record_stream_prep_recent_category(rec_gid, str(rec_gname or ""))
                        except Exception as rec_exc:
                            print(
                                f"[handler] stream_prep カテゴリ履歴の記録に失敗しました (継続): {rec_exc}",
                                file=sys.stderr,
                            )
                self.send_json({
                    "status": "success",
                    "message": "配信情報を更新しました！",
                    "channel_info": latest
                })
            else:
                self.send_json(res_data, code)
            return

        # 3. EventSub WebSocket サブスクリプション一括登録プロキシ
        if parsed.path == "/api/twitch/eventsub/subscribe":
            session_id = (req_data.get("session_id") or "").strip()
            if not session_id:
                self.send_json({"error": "session_id が必要です。"}, 400)
                return

            config = load_twitch_config()
            token_info = validate_twitch_token(config)
            if not token_info.get("valid"):
                if "error" in token_info:
                    tls_info = getattr(_server_config, "SSL_CONTEXT_INFO", {}) or {}
                    err_body = {
                        "error": "Twitch トークン検証サーバーへの接続に失敗しました。",
                        "token_info": token_info,
                    }
                    if not bool(tls_info.get("ok")):
                        err_body["code"] = "tls_store_unavailable"
                        err_body["tls_store_ok"] = False
                    self.send_json(err_body, 502)
                else:
                    self.send_json({
                        "error": "Access Token が無効または期限切れです。",
                        "token_info": token_info
                    }, 401)
                return

            # validate_twitch_token 内で自動リフレッシュされた場合に最新トークンを取り込む
            config = load_twitch_config()
            user_id = token_info.get("user_id") or config.get("broadcaster_id")
            b_id = config.get("broadcaster_id") or user_id
            if not b_id and config.get("channel_name"):
                b_id = get_broadcaster_id_by_login(config["channel_name"], config)
            if b_id and b_id != config.get("broadcaster_id"):
                save_twitch_config({"broadcaster_id": b_id})

            results = register_eventsub_subscriptions(session_id, b_id, user_id, config)
            self.send_json({
                "status": "ok",
                "broadcaster_id": b_id,
                "results": results,
                "token_info": token_info
            })
            return

        # 4. 外国語コメントの日本語自動翻訳エンドポイント
        if parsed.path == "/api/translate":
            if not _TRANSLATOR_ENABLED or translate_to_japanese is None:
                self.send_json({"error": "translator is not available", "is_translated": False}, 404)
                return
            # レート制限 (Issue #95)。超過時は 429 で返し、クライアントは
            # 後段のフォールバックを経て原文表示に劣化する
            if not _check_translate_rate(self._client_ip()):
                self.send_json({"error": "rate_limited", "is_translated": False}, 429)
                return
            text = req_data.get("text", "")
            result = translate_to_japanese(text)
            self.send_json(result)
            return

        # 5. 音声認識字幕ちゃん連動：外国語コメント検出時の翻訳言語更新（5分タイマーリセット）
        if parsed.path == "/api/subtitle/lang":
            if not _SUBTITLE_LANG_ENABLED or update_subtitle_lang_state is None:
                self.send_json({"error": "subtitle_lang is not available"}, 404)
                return
            self.send_json(update_subtitle_lang_state(req_data))
            return

        # 5-A. アバター配置の共有データ保存 (Issue #170)
        if parsed.path == "/api/avatar-layouts":
            if not _AVATAR_LAYOUTS_ENABLED:
                self.send_json({"error": "avatar layouts are not available"}, 404)
                return
            if not json_valid or not isinstance(req_data, dict):
                self.send_json({"error": "Invalid JSON body"}, 400)
                return
            self.send_json(_save_avatar_layouts(req_data))
            return

        # 5-B. PNGTuber 表示モード連動のマイク割当更新 (任意拡張フック, Issue #9)
        if parsed.path == "/api/pngtuber/mic-assignment":
            if not _PNGTUBER_MIC_ASSIGNMENT_ENABLED or not callable(_update_pngtuber_mic_assignment):
                self.send_json({"error": "Not Found"}, 404)
                return
            if not json_valid or not isinstance(req_data, dict):
                self.send_json({"error": "Invalid JSON body"}, 400)
                return
            try:
                res = _update_pngtuber_mic_assignment(req_data)
            except ValueError as exc:
                self.send_json({"error": str(exc)}, 400)
                return
            if isinstance(res, tuple) and len(res) == 2:
                self.send_json(res[0], res[1])
            else:
                self.send_json(res)
            return

        # 6. YouTube Live 設定保存・即時再接続
        if parsed.path == "/api/youtube/reconnect":
            save_payload = {}
            if "youtube_handle" in req_data:
                raw_handle = req_data["youtube_handle"]
                if raw_handle is None or (isinstance(raw_handle, str) and not raw_handle.strip()):
                    save_payload["youtube_handle"] = "@your_channel"
                else:
                    try:
                        save_payload["youtube_handle"] = validate_youtube_handle(raw_handle)
                    except ValueError as exc:
                        self.send_json({"error": str(exc)}, 400)
                        return
            if "youtube_video_id" in req_data:
                save_payload["youtube_video_id"] = str(req_data["youtube_video_id"]).strip()
            if save_payload:
                try:
                    save_twitch_config(save_payload)
                except ConfigCorruptError:
                    self._send_config_corrupt_error()
                    return
            YOUTUBE_MANAGER.force_reconnect()
            self.send_json({"status": "reconnecting", **save_payload})
            return

        # 6-B. YouTube Live テスト発火（InnerTube生アクション重複注入 → /api/youtube/poll 経由で検証）
        if parsed.path == "/api/youtube/test":
            kind = str(req_data.get("kind") or "").strip()
            res_info = YOUTUBE_MANAGER.inject_test_innertube_event(kind)
            self.send_json({"status": "ok", "kind": kind, **res_info})
            return

        # 6-B1. ツイキャス設定保存・即時再接続＆テスト発火 (Issue #131)
        if parsed.path == "/api/twitcasting/reconnect":
            if not _TWITCASTING_ENABLED or _TWITCASTING_MANAGER is None:
                self.send_json({"error": "Not Found"}, 404)
                return
            save_payload = {}
            if "twitcasting_user_id" in req_data:
                raw_uid = req_data["twitcasting_user_id"]
                if raw_uid is None:
                    save_payload["twitcasting_user_id"] = ""
                else:
                    try:
                        save_payload["twitcasting_user_id"] = _validate_twitcasting_user_id_safe(raw_uid)
                    except ValueError as exc:
                        self.send_json({"error": str(exc)}, 400)
                        return
            if save_payload:
                try:
                    save_twitch_config(
                        save_payload,
                        allow_empty_keys=("twitcasting_user_id",),
                        raise_on_error=True,
                    )
                except ConfigCorruptError:
                    self._send_config_corrupt_error()
                    return
                except Exception:
                    self.send_json(
                        {"error": "設定ファイルの保存に失敗しました。ディスク容量やアクセス権を確認してください。"},
                        500,
                    )
                    return
            _TWITCASTING_MANAGER.force_reconnect()
            self.send_json({"status": "reconnecting", **save_payload})
            return

        if parsed.path == "/api/twitcasting/test":
            if not _TWITCASTING_ENABLED or _TWITCASTING_MANAGER is None:
                self.send_json({"error": "Not Found"}, 404)
                return
            kind = str(req_data.get("kind") or "").strip()
            if kind not in ("tc-jp-chat", "tc-en-chat"):
                self.send_json({"error": f"unsupported test kind: {kind!r}"}, 400)
                return
            res_info = _TWITCASTING_MANAGER.inject_test_comment_event(kind)
            self.send_json({"status": "ok", "kind": kind, **res_info})
            return

        # 6-B2. YouTube Live 枠作成 API (既存ストリーム選択・枠作成＆紐づけ・任意カテゴリ設定)
        if parsed.path == "/api/youtube/live/stream":
            if not _YOUTUBE_LIVE_API_ENABLED or _yt_select_stream is None:
                self.send_json({"error": "Not Found"}, 404)
                return
            try:
                selected = _yt_select_stream(
                    req_data.get("stream_id"),
                    req_data.get("title", ""),
                )
                self.send_json({
                    "status": "ok",
                    "selected_stream": selected,
                    "live_status": _get_youtube_live_status(),
                })
            except Exception as exc:
                self._send_youtube_live_api_error(exc)
            return

        if parsed.path == "/api/youtube/live/broadcast":
            if not _YOUTUBE_LIVE_API_ENABLED or _yt_create_and_bind_broadcast is None:
                self.send_json({"error": "Not Found"}, 404)
                return
            try:
                has_privacy = "privacyStatus" in req_data or "privacy_status" in req_data
                privacy_val = req_data.get(
                    "privacyStatus",
                    req_data.get("privacy_status", "public"),
                )
                if "categoryId" in req_data:
                    category_val = req_data.get("categoryId")
                elif "category_id" in req_data:
                    category_val = req_data.get("category_id")
                else:
                    category_val = None
                broadcast = _yt_create_and_bind_broadcast(
                    req_data.get("title"),
                    req_data.get("description", ""),
                    privacy_val,
                    category_val,
                    privacy_key_present=has_privacy,
                )
                warnings = []
                if isinstance(broadcast, dict):
                    raw_warnings = broadcast.pop("warnings", [])
                    if isinstance(raw_warnings, list):
                        warnings = raw_warnings
                self.send_json({
                    "status": "ok",
                    "broadcast": broadcast,
                    "warnings": warnings,
                    "live_status": _get_youtube_live_status(),
                })
            except Exception as exc:
                self._send_youtube_live_api_error(exc)
            return

        # 6-B3. 配信準備補助ボード 設定保存・一括適用 API (Issue #191 Phase 1)
        if parsed.path == "/api/stream-prep/config":
            if not _STREAM_PREP_ENABLED or _update_stream_prep_config is None:
                self.send_json({"error": "Not Found"}, 404)
                return
            try:
                saved = _update_stream_prep_config(req_data)
                self.send_json({
                    "status": "ok",
                    "config": saved,
                })
            except _StreamPrepValidationError as exc:
                self.send_json({"error": str(exc)}, 400)
            except Exception as exc:
                print(f"[handler] /api/stream-prep/config failed: {exc}", file=sys.stderr)
                self.send_json({"error": "配信準備設定の保存に失敗しました。"}, 500)
            return

        if parsed.path == "/api/stream-prep/apply":
            if not _STREAM_PREP_ENABLED or _apply_stream_prep is None:
                self.send_json({"error": "Not Found"}, 404)
                return
            try:
                result = _apply_stream_prep(
                    req_data,
                    invalidate_twitch_status_cache=_invalidate_twitch_status_cache,
                )
                self.send_json(result)
            except _StreamPrepValidationError as exc:
                self.send_json({"error": str(exc)}, 400)
            except Exception as exc:
                print(f"[handler] /api/stream-prep/apply failed: {exc}", file=sys.stderr)
                self.send_json({"error": "配信準備の一括適用に失敗しました。"}, 500)
            return

        if parsed.path == "/api/stream-prep/pinned-comment/send":
            if not _STREAM_PREP_ENABLED or _execute_stream_prep_pinned_comment is None:
                self.send_json({"error": "Not Found"}, 404)
                return
            try:
                result = _execute_stream_prep_pinned_comment(
                    req_data,
                    scope_checker=lambda: _get_cached_pinned_auth_status(load_twitch_config()),
                )
                self.send_json(result)
            except _StreamPrepValidationError as exc:
                self.send_json({"error": str(exc)}, 400)
            except Exception as exc:
                print(f"[handler] /api/stream-prep/pinned-comment/send failed: {exc}", file=sys.stderr)
                self.send_json({"error": "固定コメントの送信に失敗しました。"}, 500)
            return

        # 6-C. ミニドック用：周辺アプリの一括起動・一括終了・個別起動/停止
        if parsed.path == "/api/launcher/action":
            action_name = str(req_data.get("action") or "").strip().lower()
            if execute_launcher_action is None:
                # Controller 系が無効な配布構成 (Issue #150 PR-3, page_ready は案A):
                # ウィジェットページからの読み込み完了合図だけは 200 で受け流し
                # (browser_refresh があれば記録し、無ければ no-op)、他は 404。
                if action_name == "page_ready":
                    page = str(req_data.get("page") or "")
                    if _note_page_ready is not None:
                        res = _note_page_ready(page)
                        self.send_json({"status": "ok", "action": "page_ready", "result": res})
                    else:
                        self.send_json({"ok": True, "page": page, "session_running": False})
                else:
                    self.send_json({"error": "Not Found"}, 404)
                return
            res = execute_launcher_action(req_data)
            if isinstance(res, tuple):
                self.send_json(res[0], res[1])
            else:
                # state の付与は集約モジュール (controller_status) を import する
                # handler 側で行う (launcher は集約に依存しない。Issue #150)。
                # page_ready は従来どおり state を付けない。
                if res.get("status") == "ok" and action_name != "page_ready" and get_all_launcher_status is not None:
                    res["state"] = get_all_launcher_status()
                self.send_json(res)
            return

        # 7. VOICEVOX 音声合成 (WAVバイナリ返却)
        if parsed.path in ("/api/voicevox/tts", "/api/voicevox/synthesis"):
            try:
                text = validate_voicevox_text(req_data.get("text"))
            except ValueError as e:
                self.send_json({"error": str(e)}, 400)
                return

            config = load_twitch_config()
            vs = config.get("viewer_settings") or {}
            speaker_id = req_data.get("speaker_id", vs.get("speaker_id", 3))
            speed_scale = req_data.get("speed_scale", vs.get("tts_speed", 1.05))
            volume_scale = req_data.get("volume_scale", vs.get("tts_volume", 1.0))

            try:
                wav_bytes = synthesize_voicevox_wav(
                    text=text,
                    speaker_id=speaker_id,
                    speed_scale=speed_scale,
                    volume_scale=volume_scale,
                    config=config
                )
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "audio/wav")
                    self.send_header("Content-Length", str(len(wav_bytes)))
                    self.end_headers()
                    self.wfile.write(wav_bytes)
                except (BrokenPipeError, ConnectionResetError):
                    pass
            except ValueError as e:
                self.send_json({
                    "error": f"VOICEVOX設定エラー: {e}"
                }, 400)
            except Exception as e:
                print(f"VOICEVOX synthesis error: {e}")
                self.send_json({
                    "error": f"VOICEVOX音声合成エラー: {e}"
                }, 502)
            return

        self.send_json({"error": "Not Found"}, 404)

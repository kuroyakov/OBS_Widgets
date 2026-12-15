"""
YouTube Live 枠作成・既存ストリーム選択モジュール (server/youtube_live_api.py)

Google OAuth 2.0 認可、YouTube Data API v3 によるチャンネル既存ストリーム一覧取得
(liveStreams.list)、選択済みストリームへの自動開始/自動停止付き配信枠作成・紐づけ
(liveBroadcasts.insert -> liveBroadcasts.bind)、および任意指定時の動画カテゴリ設定
(videos.list -> videos.update) を Python 標準ライブラリのみで提供する。

注意:
- チャット読み取り (server/youtube_chat.py / InnerTube) とは独立しており変更しない。
- クライアント資格情報 (youtube_api_client_secret.json) と状態 (youtube_api_state.json) が
  揃っていない状態では完全に不活性（外部 API 未呼出）とする。
- アクセストークンはメモリキャッシュ専用とし、状態ファイルには永続化しない。
- ストリームキー (streamName) および RTMPS URL は保存・返却・表示・ログ出力しない。
- 定期ポーリングによる配信状態推測は行わない。
"""

from datetime import datetime, timezone
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from .config import BASE_DIR, DATA_DIR, SSL_CONTEXT, load_twitch_config, migrate_legacy_file
from .event_log import log_event

YOUTUBE_CLIENT_SECRET_FILE = os.path.join(DATA_DIR, "youtube_api_client_secret.json")
YOUTUBE_API_STATE_FILE = os.path.join(DATA_DIR, "youtube_api_state.json")
_DEFAULT_YOUTUBE_CLIENT_SECRET_FILE = YOUTUBE_CLIENT_SECRET_FILE
_DEFAULT_YOUTUBE_API_STATE_FILE = YOUTUBE_API_STATE_FILE
_LEGACY_YOUTUBE_CLIENT_SECRET_FILE = os.path.join(BASE_DIR, "youtube_api_client_secret.json")
_LEGACY_YOUTUBE_API_STATE_FILE = os.path.join(BASE_DIR, "youtube_api_state.json")


def _resolve_client_secret_path(client_secret_file=None):
    path = client_secret_file or YOUTUBE_CLIENT_SECRET_FILE
    if path == _DEFAULT_YOUTUBE_CLIENT_SECRET_FILE:
        migrate_legacy_file(_LEGACY_YOUTUBE_CLIENT_SECRET_FILE, path)
    return path


def _resolve_state_file_path(state_file=None):
    target = state_file or YOUTUBE_API_STATE_FILE
    if target == _DEFAULT_YOUTUBE_API_STATE_FILE:
        migrate_legacy_file(_LEGACY_YOUTUBE_API_STATE_FILE, target)
    return target

# Google OAuth 2.0 はリダイレクト URI の事前登録一致が厳密なため固定値を使う
YOUTUBE_REDIRECT_URI = "http://localhost:8080/api/youtube/callback"
YOUTUBE_OAUTH_SCOPE = "https://www.googleapis.com/auth/youtube.force-ssl"

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
YOUTUBE_API_BASE = "https://www.googleapis.com/youtube/v3"
YOUTUBE_WATCH_URL_PREFIX = "https://www.youtube.com/watch?v="

ACCESS_TOKEN_REFRESH_MARGIN_SEC = 60.0
DEFAULT_REQUEST_TIMEOUT_SEC = 10
BROADCAST_START_OFFSET_SEC = 30.0
MAX_STREAM_LIST_PAGES = 5
ALLOWED_PRIVACY_STATUSES = frozenset({"public", "unlisted", "private"})

# YouTube Data API v3 の標準付与可能カテゴリ 14 種（JP / グローバル共通 assignable=true）
YOUTUBE_VIDEO_CATEGORIES = (
    {"id": "1", "title": "映画とアニメ"},
    {"id": "2", "title": "自動車と乗り物"},
    {"id": "10", "title": "音楽"},
    {"id": "15", "title": "ペットと動物"},
    {"id": "17", "title": "スポーツ"},
    {"id": "19", "title": "旅行とイベント"},
    {"id": "20", "title": "ゲーム"},
    {"id": "22", "title": "ブログ"},
    {"id": "23", "title": "コメディー"},
    {"id": "24", "title": "エンターテイメント"},
    {"id": "25", "title": "ニュースと政治"},
    {"id": "26", "title": "ハウツーとスタイル"},
    {"id": "27", "title": "教育"},
    {"id": "28", "title": "科学と技術"},
)
YOUTUBE_CATEGORY_TITLES = {item["id"]: item["title"] for item in YOUTUBE_VIDEO_CATEGORIES}
ALLOWED_YOUTUBE_CATEGORY_IDS = frozenset(YOUTUBE_CATEGORY_TITLES)

ERROR_CATEGORY_LABELS = {
    "auth_expired": "認証失効",
    "quota_exceeded": "クォータ超過",
    "invalid_input": "入力不正",
    "other": "その他",
}

_AUTH_ERROR_CODES = frozenset({
    "invalid_grant",
    "invalid_token",
    "unauthorized_client",
    "invalid_client",
})
_AUTH_API_REASONS = frozenset({
    "authError",
    "unauthorized",
    "insufficientPermissions",
})
_QUOTA_API_REASONS = frozenset({
    "quotaExceeded",
    "dailyLimitExceeded",
    "rateLimitExceeded",
    "userRateLimitExceeded",
})
_INVALID_INPUT_API_REASONS = frozenset({
    "badRequest",
    "invalidParameter",
    "invalidTitle",
    "invalidDescription",
    "invalidScheduledStartTime",
    "invalidPrivacyStatus",
    "invalidVideoCategoryId",
    "required",
})

_STATE_LOCK = threading.RLock()
_REFRESH_LOCK = threading.RLock()
_TOKEN_CACHE_LOCK = threading.RLock()

# アクセストークンはディスクへ書き出さずメモリ上のみに保持する
_TOKEN_CACHE = {
    "access_token": "",
    "expires_at": 0.0,
    "state_file": None,
    "channel_id": "",
}


class YouTubeLiveApiError(Exception):
    """分類済みの YouTube Live API / 入力検証エラー。"""

    def __init__(self, message, category="other", status_code=400, reason=""):
        super().__init__(message)
        self.message = str(message)
        self.category = category if category in ERROR_CATEGORY_LABELS else "other"
        self.label = ERROR_CATEGORY_LABELS[self.category]
        self.status_code = int(status_code)
        self.reason = str(reason or "")


def _default_state():
    return {
        "refresh_token": "",
        "channel_id": "",
        "channel_title": "",
        "channel_custom_url": "",
        "reauth_required": False,
        "reauth_reason": "",
        "authorized_at": "",
        "selected_stream": None,
        "last_broadcast": None,
    }


def _now_iso(now_ts):
    return datetime.fromtimestamp(float(now_ts), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clear_token_cache():
    with _TOKEN_CACHE_LOCK:
        _TOKEN_CACHE["access_token"] = ""
        _TOKEN_CACHE["expires_at"] = 0.0
        _TOKEN_CACHE["state_file"] = None
        _TOKEN_CACHE["channel_id"] = ""


def _set_token_cache(access_token, expires_in, state_file, channel_id, now_ts):
    try:
        ttl = max(0.0, float(expires_in))
    except (TypeError, ValueError):
        ttl = 3600.0
    with _TOKEN_CACHE_LOCK:
        _TOKEN_CACHE["access_token"] = str(access_token)
        _TOKEN_CACHE["expires_at"] = float(now_ts) + ttl
        _TOKEN_CACHE["state_file"] = os.path.abspath(state_file)
        _TOKEN_CACHE["channel_id"] = str(channel_id or "")


def _get_cached_access_token(state_file, channel_id, now_ts):
    abs_state = os.path.abspath(state_file)
    with _TOKEN_CACHE_LOCK:
        tok = _TOKEN_CACHE["access_token"]
        if not tok:
            return ""
        if _TOKEN_CACHE["state_file"] != abs_state:
            return ""
        if channel_id and _TOKEN_CACHE["channel_id"] and _TOKEN_CACHE["channel_id"] != channel_id:
            return ""
        if float(now_ts) >= (_TOKEN_CACHE["expires_at"] - ACCESS_TOKEN_REFRESH_MARGIN_SEC):
            return ""
        return tok


def _is_placeholder_value(val):
    return isinstance(val, str) and val.strip().upper().startswith("YOUR_")


def inspect_client_secret(client_secret_file=None):
    """youtube_api_client_secret.json を検査し、設定メタ情報とエラーを返す（秘密値は返さない）。"""
    path = _resolve_client_secret_path(client_secret_file)
    if not os.path.isfile(path):
        return {
            "configured": False,
            "client_type": "",
            "redirect_uri_warning": False,
            "error": "",
            "credentials": None,
        }

    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception as e:
        return {
            "configured": False,
            "client_type": "",
            "redirect_uri_warning": False,
            "error": f"クライアント設定 JSON を読み込めません: {type(e).__name__}",
            "credentials": None,
        }

    if not isinstance(raw, dict):
        return {
            "configured": False,
            "client_type": "",
            "redirect_uri_warning": False,
            "error": "クライアント設定 JSON のルートはオブジェクトである必要があります",
            "credentials": None,
        }

    client_type = ""
    section = None
    for key in ("web", "installed"):
        if key in raw:
            if not isinstance(raw[key], dict):
                return {
                    "configured": False,
                    "client_type": "",
                    "redirect_uri_warning": False,
                    "error": f"クライアント設定 '{key}' がオブジェクトではありません",
                    "credentials": None,
                }
            client_type = key
            section = raw[key]
            break

    if section is None:
        return {
            "configured": False,
            "client_type": "",
            "redirect_uri_warning": False,
            "error": "クライアント設定に 'web' または 'installed' セクションがありません",
            "credentials": None,
        }

    client_id = section.get("client_id")
    client_secret = section.get("client_secret")
    if (
        not isinstance(client_id, str)
        or not isinstance(client_secret, str)
        or not client_id.strip()
        or not client_secret.strip()
        or _is_placeholder_value(client_id)
        or _is_placeholder_value(client_secret)
    ):
        return {
            "configured": False,
            "client_type": client_type,
            "redirect_uri_warning": False,
            "error": "client_id または client_secret が未設定・不正・プレースホルダです",
            "credentials": None,
        }

    redirect_uri_warning = False
    if client_type == "web":
        redirects = section.get("redirect_uris")
        if not isinstance(redirects, list) or YOUTUBE_REDIRECT_URI not in [
            str(u).strip() for u in redirects if isinstance(u, str)
        ]:
            redirect_uri_warning = True

    return {
        "configured": True,
        "client_type": client_type,
        "redirect_uri_warning": redirect_uri_warning,
        "error": "",
        "credentials": {
            "client_id": client_id.strip(),
            "client_secret": client_secret.strip(),
            "client_type": client_type,
            "redirect_uri_warning": redirect_uri_warning,
        },
    }


def load_client_secret(client_secret_file=None):
    """有効なクライアント資格情報 dict を返す。未設定・不正時は None。"""
    return inspect_client_secret(client_secret_file)["credentials"]


def _open_private_exclusive(path, binary=False):
    """作成瞬間から 0o600（POSIX）の排他ファイルを開いて返す。"""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    fd = os.open(path, flags, 0o600)
    try:
        if os.name == "posix":
            os.fchmod(fd, 0o600)
        mode = "wb" if binary else "w"
        if binary:
            return os.fdopen(fd, mode)
        return os.fdopen(fd, mode, encoding="utf-8")
    except Exception:
        os.close(fd)
        raise


def _backup_corrupt_state_file(state_file):
    try:
        with open(state_file, "rb") as f:
            corrupt = f.read()
    except OSError:
        return
    if not corrupt:
        return
    abs_state = os.path.abspath(state_file)
    parent_dir = os.path.dirname(abs_state)
    corrupt_prefix = os.path.basename(abs_state) + ".corrupt"
    try:
        if parent_dir and os.path.isdir(parent_dir):
            for entry in sorted(os.listdir(parent_dir)):
                if entry == corrupt_prefix or entry.startswith(corrupt_prefix + "-"):
                    candidate = os.path.join(parent_dir, entry)
                    if os.path.isfile(candidate):
                        try:
                            with open(candidate, "rb") as f:
                                if f.read() == corrupt:
                                    return
                        except OSError:
                            pass
        backup = state_file + ".corrupt"
        if os.path.exists(backup):
            base_backup = state_file + ".corrupt-" + time.strftime("%Y%m%d%H%M%S")
            backup = base_backup
            suffix = 1
            while os.path.exists(backup):
                backup = f"{base_backup}-{suffix}"
                suffix += 1
        with _open_private_exclusive(backup, binary=True) as f:
            f.write(corrupt)
        print(f"[youtube_live_api] 破損した状態ファイルを退避しました: {backup}")
    except OSError as e:
        print(f"[youtube_live_api] 破損状態ファイルの退避に失敗しました: {type(e).__name__}")


def _sanitize_loaded_state(loaded):
    state = _default_state()
    for str_key in (
        "refresh_token",
        "channel_id",
        "channel_title",
        "channel_custom_url",
        "reauth_reason",
        "authorized_at",
    ):
        val = loaded.get(str_key)
        if isinstance(val, str) and not _is_placeholder_value(val):
            state[str_key] = val.strip()

    state["reauth_required"] = loaded.get("reauth_required") is True

    # 旧フォーマットの reusable_stream は意図的に無視して自動選択しない (T2 安全移行)
    sel = loaded.get("selected_stream")
    if isinstance(sel, dict) and isinstance(sel.get("stream_id"), str):
        sid = sel["stream_id"].strip()
        if (
            sid
            and len(sid) <= 256
            and "<" not in sid
            and ">" not in sid
            and not any(ord(ch) < 32 or ord(ch) == 127 for ch in sid)
        ):
            raw_title = sel.get("title")
            clean_title = raw_title.strip()[:200] if isinstance(raw_title, str) else ""
            state["selected_stream"] = {
                "stream_id": sid,
                "title": clean_title,
            }

    lb = loaded.get("last_broadcast")
    if isinstance(lb, dict) and isinstance(lb.get("broadcast_id"), str) and lb["broadcast_id"].strip():
        bid = lb["broadcast_id"].strip()
        watch_url = str(lb.get("watch_url") or "").strip()
        if not watch_url.startswith(YOUTUBE_WATCH_URL_PREFIX):
            watch_url = f"{YOUTUBE_WATCH_URL_PREFIX}{bid}"
        raw_cat_id = lb.get("category_id")
        clean_cat_id = raw_cat_id.strip() if isinstance(raw_cat_id, str) else ""
        if clean_cat_id not in ALLOWED_YOUTUBE_CATEGORY_IDS:
            clean_cat_id = ""
        raw_cat_title = lb.get("category_title")
        clean_cat_title = (
            raw_cat_title.strip()
            if isinstance(raw_cat_title, str) and raw_cat_title.strip()
            else YOUTUBE_CATEGORY_TITLES.get(clean_cat_id, "")
        )
        if not clean_cat_id:
            clean_cat_title = ""
        raw_cat_applied = lb.get("category_applied")
        if raw_cat_applied is True:
            clean_cat_applied = True
        elif raw_cat_applied is False:
            clean_cat_applied = False
        else:
            clean_cat_applied = None
        state["last_broadcast"] = {
            "broadcast_id": bid,
            "title": str(lb.get("title") or "").strip(),
            "description": str(lb.get("description") or ""),
            "privacy_status": str(lb.get("privacy_status") or "public").strip(),
            "watch_url": watch_url,
            "life_cycle_status": str(lb.get("life_cycle_status") or "").strip(),
            "scheduled_start_time": str(lb.get("scheduled_start_time") or "").strip(),
            "stream_id": str(lb.get("stream_id") or "").strip(),
            "category_id": clean_cat_id,
            "category_title": clean_cat_title,
            "category_applied": clean_cat_applied,
            "created_at": str(lb.get("created_at") or "").strip(),
        }

    return state


def load_youtube_api_state(state_file=None):
    """youtube_api_state.json をロック下で安全に読み込む。破損時は退避して既定状態を返す。"""
    target = _resolve_state_file_path(state_file)
    with _STATE_LOCK:
        if not os.path.exists(target):
            return _default_state()
        try:
            with open(target, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                return _sanitize_loaded_state(loaded)
            print("[youtube_live_api] youtube_api_state.json のルートが JSON オブジェクトではありません")
            _backup_corrupt_state_file(target)
        except Exception as e:
            print(f"[youtube_live_api] youtube_api_state.json の読み込みに失敗しました: {type(e).__name__}")
            _backup_corrupt_state_file(target)
        return _default_state()


def _write_state_atomic(state, state_file=None):
    """状態 dict を作成瞬間から POSIX 0o600 で一時ファイルに fsync 書き込みし os.replace で置換する。"""
    target = _resolve_state_file_path(state_file)
    parent_dir = os.path.dirname(os.path.abspath(target))
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)
    tmp_file = f"{target}.tmp.{threading.get_ident()}"
    try:
        if os.path.lexists(tmp_file):
            os.remove(tmp_file)
        with _open_private_exclusive(tmp_file, binary=False) as f:
            json.dump(state, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_file, target)
    except Exception as e:
        print(f"[youtube_live_api] youtube_api_state.json の保存に失敗しました: {type(e).__name__}")
        try:
            if os.path.lexists(tmp_file):
                os.remove(tmp_file)
        except OSError:
            pass
        raise


def _update_state(mutator, state_file=None):
    """単一ロック範囲内で read-modify-write を実行する (T2)。"""
    target = _resolve_state_file_path(state_file)
    with _STATE_LOCK:
        current = load_youtube_api_state(target)
        updated = mutator(current)
        if updated is None:
            updated = current
        _write_state_atomic(updated, target)
        return updated


def _public_stream_summary(selected_stream):
    """通常レスポンス向けの非秘密ストリーム概要を返す（URL・キーは含めない）。"""
    if not isinstance(selected_stream, dict) or not selected_stream.get("stream_id"):
        return None
    return {
        "stream_id": str(selected_stream.get("stream_id") or "").strip(),
        "title": str(selected_stream.get("title") or "").strip(),
    }


def _compute_activation(secret_info, state):
    """単一有効化スイッチ: クライアントJSON・refresh_token・非要再認可がすべて揃った場合のみ True。"""
    client_ok = bool(secret_info.get("configured"))
    has_refresh = bool(state.get("refresh_token"))
    reauth_required = bool(state.get("reauth_required"))
    active = bool(client_ok and has_refresh and not reauth_required)
    if not client_ok:
        status_state = "unconfigured"
    elif reauth_required:
        status_state = "reauth_required"
    elif not has_refresh:
        status_state = "unauthorized"
    else:
        status_state = "authorized"
    return active, status_state


def _require_active_state(client_secret_file=None, state_file=None):
    """単一有効化スイッチを検証し、不活性・要再認可時は分類済み例外を送出する。"""
    target_state_file = state_file or YOUTUBE_API_STATE_FILE
    secret_info = inspect_client_secret(client_secret_file)
    state = load_youtube_api_state(target_state_file)
    active, status_state = _compute_activation(secret_info, state)
    if not active:
        if status_state == "reauth_required":
            raise YouTubeLiveApiError(
                "Google 認証の再認可が必要です。",
                category="auth_expired",
                status_code=401,
                reason=state.get("reauth_reason") or "reauth_required",
            )
        raise YouTubeLiveApiError(
            "YouTube Live API が未設定または未認可です。",
            category="other",
            status_code=400,
            reason=status_state,
        )
    return secret_info, state, target_state_file


def get_youtube_live_status(client_secret_file=None, state_file=None):
    """管理ページ向けの非秘密ステータスを返す（外部 API は呼ばない）。"""
    secret_info = inspect_client_secret(client_secret_file)
    state = load_youtube_api_state(state_file)
    active, status_state = _compute_activation(secret_info, state)
    visible_in_status = status_state in ("authorized", "reauth_required")
    stream_summary = (
        _public_stream_summary(state.get("selected_stream"))
        if visible_in_status
        else None
    )
    last_broadcast = state.get("last_broadcast") if visible_in_status else None
    return {
        "state": status_state,
        "active": active,
        "client_secret_configured": bool(secret_info["configured"]),
        "client_type": secret_info["client_type"],
        "client_secret_error": secret_info["error"],
        "redirect_uri": YOUTUBE_REDIRECT_URI,
        "redirect_uri_warning": bool(secret_info["redirect_uri_warning"]),
        "has_refresh_token": bool(state.get("refresh_token")),
        "reauth_required": bool(state.get("reauth_required")),
        "reauth_reason": state.get("reauth_reason", ""),
        "channel_id": state.get("channel_id", ""),
        "channel_title": state.get("channel_title", ""),
        "channel_custom_url": state.get("channel_custom_url", ""),
        "authorized_at": state.get("authorized_at", ""),
        "stream_selected": stream_summary is not None,
        "selected_stream": stream_summary,
        "last_broadcast": last_broadcast,
        "categories": [dict(c) for c in YOUTUBE_VIDEO_CATEGORIES],
    }


def is_youtube_live_api_active(client_secret_file=None, state_file=None):
    """機能が有効化されているかを単一スイッチで判定する。"""
    secret_info = inspect_client_secret(client_secret_file)
    state = load_youtube_api_state(state_file)
    active, _ = _compute_activation(secret_info, state)
    return active


def _default_transport(url, method="GET", headers=None, body_bytes=None, timeout=DEFAULT_REQUEST_TIMEOUT_SEC):
    """urllib.request による標準 HTTPS トランスポート。(status_code, raw_bytes) を返す。"""
    req = urllib.request.Request(
        url,
        data=body_bytes,
        headers=headers or {},
        method=method,
    )
    try:
        with urllib.request.urlopen(req, context=SSL_CONTEXT, timeout=timeout) as resp:
            return int(resp.status), resp.read()
    except urllib.error.HTTPError as e:
        raw = e.read() if e.fp else b""
        return int(e.code), raw


def _parse_json_bytes(raw_bytes):
    if not raw_bytes:
        return {}
    try:
        data = json.loads(raw_bytes.decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _extract_google_error_details(status_code, payload):
    """Google OAuth / YouTube API エラー JSON から (oauth_error, reason, message) を抽出する。"""
    oauth_error = str(payload.get("error") or "") if isinstance(payload.get("error"), str) else ""
    oauth_desc = str(payload.get("error_description") or "")

    err_obj = payload.get("error") if isinstance(payload.get("error"), dict) else {}
    api_message = str(err_obj.get("message") or oauth_desc or oauth_error or f"HTTP {status_code}")
    reasons = []
    errors_list = err_obj.get("errors")
    if isinstance(errors_list, list):
        for item in errors_list:
            if isinstance(item, dict) and isinstance(item.get("reason"), str):
                reasons.append(item["reason"])
    if isinstance(err_obj.get("status"), str):
        reasons.append(err_obj["status"])
    primary_reason = reasons[0] if reasons else oauth_error
    return oauth_error, reasons, primary_reason, api_message


def classify_google_api_error(status_code, payload, *, for_token_endpoint=False):
    """Google OAuth / YouTube Data API エラーを 4 分類へマップする (T6)。"""
    oauth_error, reasons, primary_reason, api_message = _extract_google_error_details(
        status_code, payload if isinstance(payload, dict) else {}
    )
    reason_set = set(reasons)

    # OAuth 失効・無効化エラーは HTTP 400 でも auth_expired と判定する
    if oauth_error in _AUTH_ERROR_CODES or reason_set & _AUTH_API_REASONS:
        return YouTubeLiveApiError(
            f"Google 認証が失効または無効になりました ({primary_reason or status_code})。再認可してください。",
            category="auth_expired",
            status_code=401,
            reason=primary_reason or oauth_error,
        )

    if status_code == 401:
        return YouTubeLiveApiError(
            "Google 認証の有効期限切れまたは無効です。再認可してください。",
            category="auth_expired",
            status_code=401,
            reason=primary_reason or "http_401",
        )

    if reason_set & _QUOTA_API_REASONS or status_code == 429:
        return YouTubeLiveApiError(
            "YouTube Data API のクォータ上限またはレート制限に達しました。時間をおいて再試行してください。",
            category="quota_exceeded",
            status_code=429,
            reason=primary_reason or "quotaExceeded",
        )

    if "liveStreamingNotEnabled" in reason_set:
        return YouTubeLiveApiError(
            "この YouTube チャンネルではライブ配信がまだ有効化されていません（YouTube Studio でライブ配信を有効にしてください）。",
            category="other",
            status_code=403,
            reason="liveStreamingNotEnabled",
        )

    if not for_token_endpoint and (
        status_code == 400 or bool(reason_set & _INVALID_INPUT_API_REASONS)
    ):
        return YouTubeLiveApiError(
            f"入力内容が YouTube API に拒否されました: {api_message}",
            category="invalid_input",
            status_code=400,
            reason=primary_reason or "badRequest",
        )

    http_out = status_code if 400 <= status_code < 500 else 502
    return YouTubeLiveApiError(
        f"YouTube API 呼び出しでエラーが発生しました (HTTP {status_code}: {api_message})",
        category="other",
        status_code=http_out,
        reason=primary_reason or f"http_{status_code}",
    )


def _mark_reauth_required(reason, state_file=None):
    """恒久的な認証失効時に選択済みストリームや直近枠を保持したまま reauth_required を立てる (T2/T6)。"""
    _clear_token_cache()

    def _mutate(state):
        state["reauth_required"] = True
        state["reauth_reason"] = str(reason or "auth_expired")
        return state

    _update_state(_mutate, state_file=state_file)
    log_event("youtube-live.reauth-required", {"reason": str(reason or "auth_expired")})


def build_authorization_url(state, client_secret_file=None):
    """Google OAuth 2.0 認可 URL を組み立てる。"""
    if not isinstance(state, str) or not state.strip():
        raise YouTubeLiveApiError("OAuth state が不正です", category="invalid_input", status_code=400)
    creds = load_client_secret(client_secret_file)
    if creds is None:
        raise YouTubeLiveApiError(
            "youtube_api_client_secret.json が未設定または不正です",
            category="other",
            status_code=400,
            reason="unconfigured",
        )
    params = urllib.parse.urlencode({
        "client_id": creds["client_id"],
        "redirect_uri": YOUTUBE_REDIRECT_URI,
        "response_type": "code",
        "scope": YOUTUBE_OAUTH_SCOPE,
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
    })
    return f"{GOOGLE_AUTH_URL}?{params}"


def _extract_configured_channel_target(configured_youtube_handle):
    """twitch_config.json の youtube_handle から観測可能なチャンネル識別子だけを抽出する (T9)。"""
    raw = str(configured_youtube_handle or "").strip()
    if not raw or raw.lower() == "@your_channel":
        return None

    if "://" in raw:
        try:
            parsed = urllib.parse.urlsplit(raw)
        except ValueError:
            return None
        segs = [s for s in urllib.parse.unquote(parsed.path).split("/") if s]
        if len(segs) >= 2 and segs[0].lower() == "channel" and segs[1].startswith("UC"):
            return ("channel_id", segs[1])
        if segs and segs[0].startswith("@") and len(segs[0]) > 1:
            return ("handle", segs[0])
        return None

    if raw.startswith("/channel/"):
        cid = raw[len("/channel/"):].split("/", 1)[0].strip()
        return ("channel_id", cid) if cid.startswith("UC") else None

    if raw.startswith("/@"):
        h = raw[1:].split("/", 1)[0].strip()
        return ("handle", h) if len(h) > 1 else None

    if raw.startswith("UC") and len(raw) >= 20 and not raw.startswith("@"):
        return ("channel_id", raw)

    return ("handle", raw)


def check_channel_match(channel_item, configured_youtube_handle):
    """channels.list?part=snippet&mine=true の実レスポンスと設定値を比較する (T9 準拠)。

    戻り値: (verdict, detail_dict)
    verdict は "matched" / "mismatch" / "skipped"。
    """
    target = _extract_configured_channel_target(configured_youtube_handle)
    if target is None:
        return "skipped", {"reason": "not_configured"}

    kind, expected = target
    actual_id = str(channel_item.get("id") or "").strip()
    snippet = channel_item.get("snippet") if isinstance(channel_item.get("snippet"), dict) else {}
    custom_url = str(snippet.get("customUrl") or "").strip()

    if kind == "channel_id":
        if actual_id == expected:
            return "matched", {"expected_type": "channel_id"}
        return "mismatch", {
            "expected_type": "channel_id",
            "expected": expected,
            "actual": actual_id,
        }

    # ハンドル指定時は API の snippet.customUrl が存在する時だけ比較し、欠落時は推測しない
    if not custom_url:
        return "skipped", {"reason": "custom_url_missing"}

    norm_expected = "@" + expected.lstrip("@").strip().lower()
    norm_actual = "@" + custom_url.lstrip("@").strip().lower()
    if norm_actual == norm_expected:
        return "matched", {"expected_type": "handle"}
    return "mismatch", {
        "expected_type": "handle",
        "expected": norm_expected,
        "actual": norm_actual,
    }


def _transport_post_form(transport_fn, url, form_dict, timeout=DEFAULT_REQUEST_TIMEOUT_SEC):
    body = urllib.parse.urlencode(form_dict).encode("utf-8")
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    try:
        status, raw = transport_fn(url, method="POST", headers=headers, body_bytes=body, timeout=timeout)
    except Exception as e:
        raise YouTubeLiveApiError(
            f"Google 認証サーバーへの接続に失敗しました: {type(e).__name__}",
            category="other",
            status_code=502,
            reason="network_error",
        ) from e
    return status, _parse_json_bytes(raw)


def _transport_youtube_json(transport_fn, url, access_token, method="GET", body_obj=None, timeout=DEFAULT_REQUEST_TIMEOUT_SEC):
    headers = {"Authorization": f"Bearer {access_token}"}
    body_bytes = None
    if body_obj is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
        body_bytes = json.dumps(body_obj, ensure_ascii=False).encode("utf-8")
    elif method == "POST":
        body_bytes = b""
    try:
        status, raw = transport_fn(url, method=method, headers=headers, body_bytes=body_bytes, timeout=timeout)
    except Exception as e:
        raise YouTubeLiveApiError(
            f"YouTube API への接続に失敗しました: {type(e).__name__}",
            category="other",
            status_code=502,
            reason="network_error",
        ) from e
    return status, _parse_json_bytes(raw)


def exchange_authorization_code(
    code,
    *,
    client_secret_file=None,
    state_file=None,
    configured_youtube_handle=None,
    transport=None,
    time_fn=None,
):
    """認可コードをトークン交換し、チャンネル検証のうえ状態を永続化する。"""
    if not isinstance(code, str) or not code.strip():
        raise YouTubeLiveApiError("認可コードがありません", category="invalid_input", status_code=400)

    creds = load_client_secret(client_secret_file)
    if creds is None:
        raise YouTubeLiveApiError(
            "youtube_api_client_secret.json が未設定または不正です",
            category="other",
            status_code=400,
            reason="unconfigured",
        )

    tf = transport or _default_transport
    clock = time_fn or time.time
    target_state_file = state_file or YOUTUBE_API_STATE_FILE

    status, token_payload = _transport_post_form(
        tf,
        GOOGLE_TOKEN_URL,
        {
            "code": code.strip(),
            "client_id": creds["client_id"],
            "client_secret": creds["client_secret"],
            "redirect_uri": YOUTUBE_REDIRECT_URI,
            "grant_type": "authorization_code",
        },
    )
    if status < 200 or status >= 300 or not token_payload.get("access_token"):
        raise classify_google_api_error(status, token_payload, for_token_endpoint=True)

    access_token = str(token_payload["access_token"]).strip()
    expires_in = token_payload.get("expires_in", 3600)
    new_refresh_token = str(token_payload.get("refresh_token") or "").strip()

    ch_url = f"{YOUTUBE_API_BASE}/channels?part=snippet&mine=true"
    ch_status, ch_payload = _transport_youtube_json(tf, ch_url, access_token, method="GET")
    if ch_status < 200 or ch_status >= 300:
        raise classify_google_api_error(ch_status, ch_payload)

    items = ch_payload.get("items")
    if not isinstance(items, list) or not items or not isinstance(items[0], dict):
        raise YouTubeLiveApiError(
            "この Google アカウントに YouTube チャンネルが見つかりません",
            category="other",
            status_code=400,
            reason="channel_not_found",
        )

    channel_item = items[0]
    channel_id = str(channel_item.get("id") or "").strip()
    if not channel_id:
        raise YouTubeLiveApiError(
            "YouTube チャンネル ID を取得できませんでした",
            category="other",
            status_code=502,
            reason="channel_id_missing",
        )
    snippet = channel_item.get("snippet") if isinstance(channel_item.get("snippet"), dict) else {}
    channel_title = str(snippet.get("title") or "").strip()
    channel_custom_url = str(snippet.get("customUrl") or "").strip()

    if configured_youtube_handle is None:
        configured_youtube_handle = load_twitch_config().get("youtube_handle", "")

    verdict, detail = check_channel_match(channel_item, configured_youtube_handle)
    if verdict == "mismatch":
        log_event("youtube-live.channel-mismatch", {
            "expected_type": detail.get("expected_type", ""),
            "expected": detail.get("expected", ""),
            "actual": detail.get("actual", ""),
        })
        raise YouTubeLiveApiError(
            "認可された YouTube チャンネルが設定済みチャンネルと一致しません",
            category="auth_expired",
            status_code=403,
            reason="channel_mismatch",
        )
    if verdict == "skipped" and detail.get("reason") == "custom_url_missing":
        log_event("youtube-live.channel-check-skipped", {"reason": "custom_url_missing"})

    now_ts = clock()

    def _apply_auth(state):
        prev_channel_id = state.get("channel_id", "")
        prev_reauth_required = state.get("reauth_required") is True
        same_channel = bool(prev_channel_id) and prev_channel_id == channel_id
        if new_refresh_token:
            effective_refresh = new_refresh_token
        elif same_channel and not prev_reauth_required:
            effective_refresh = state.get("refresh_token", "")
        else:
            effective_refresh = ""
        if not effective_refresh:
            raise YouTubeLiveApiError(
                "refresh_token を取得できませんでした。Google アカウント連携をやり直してください。",
                category="auth_expired",
                status_code=400,
                reason="missing_refresh_token",
            )
        if prev_channel_id and prev_channel_id != channel_id:
            # 別チャンネルへの切り替え認可時のみ旧チャンネルの選択済みストリーム・枠履歴をクリアする
            state["selected_stream"] = None
            state["last_broadcast"] = None
        state["refresh_token"] = effective_refresh
        state["channel_id"] = channel_id
        state["channel_title"] = channel_title
        state["channel_custom_url"] = channel_custom_url
        state["reauth_required"] = False
        state["reauth_reason"] = ""
        state["authorized_at"] = _now_iso(now_ts)
        return state

    _update_state(_apply_auth, state_file=target_state_file)
    _set_token_cache(access_token, expires_in, target_state_file, channel_id, now_ts)
    log_event("youtube-live.authorized", {
        "channel_id": channel_id,
        "channel_title": channel_title,
        "match_verdict": verdict,
    })
    return get_youtube_live_status(client_secret_file=client_secret_file, state_file=target_state_file)


def refresh_access_token(
    *,
    client_secret_file=None,
    state_file=None,
    transport=None,
    time_fn=None,
    force=False,
):
    """メモリキャッシュまたは refresh_token から有効なアクセストークンを返す。"""
    target_state_file = state_file or YOUTUBE_API_STATE_FILE
    tf = transport or _default_transport
    clock = time_fn or time.time

    with _REFRESH_LOCK:
        secret_info = inspect_client_secret(client_secret_file)
        state = load_youtube_api_state(target_state_file)
        active, status_state = _compute_activation(secret_info, state)
        if not active:
            _clear_token_cache()
            if status_state == "reauth_required":
                raise YouTubeLiveApiError(
                    "Google 認証の再認可が必要です。",
                    category="auth_expired",
                    status_code=401,
                    reason=state.get("reauth_reason") or "reauth_required",
                )
            raise YouTubeLiveApiError(
                "YouTube Live API が未設定または未認可です。",
                category="other",
                status_code=400,
                reason=status_state,
            )

        now_ts = clock()
        if not force:
            cached = _get_cached_access_token(target_state_file, state.get("channel_id", ""), now_ts)
            if cached:
                return cached

        creds = secret_info["credentials"]
        status, payload = _transport_post_form(
            tf,
            GOOGLE_TOKEN_URL,
            {
                "client_id": creds["client_id"],
                "client_secret": creds["client_secret"],
                "refresh_token": state["refresh_token"],
                "grant_type": "refresh_token",
            },
        )
        if status < 200 or status >= 300 or not payload.get("access_token"):
            err = classify_google_api_error(status, payload, for_token_endpoint=True)
            if err.category == "auth_expired":
                _mark_reauth_required(err.reason or "refresh_failed", state_file=target_state_file)
            raise err

        new_access = str(payload["access_token"]).strip()
        expires_in = payload.get("expires_in", 3600)
        rotated_refresh = str(payload.get("refresh_token") or "").strip()
        if rotated_refresh and rotated_refresh != state["refresh_token"]:
            def _save_rotated(cur):
                cur["refresh_token"] = rotated_refresh
                return cur
            _update_state(_save_rotated, state_file=target_state_file)

        _set_token_cache(new_access, expires_in, target_state_file, state.get("channel_id", ""), now_ts)
        return new_access


def _youtube_api_request(
    path_and_query,
    *,
    method="GET",
    body_obj=None,
    client_secret_file=None,
    state_file=None,
    transport=None,
    time_fn=None,
):
    """YouTube Data API v3 を呼び出す（401 時は 1 回だけリフレッシュして再試行）。"""
    tf = transport or _default_transport
    clock = time_fn or time.time
    url = f"{YOUTUBE_API_BASE}/{path_and_query.lstrip('/')}"

    access_token = refresh_access_token(
        client_secret_file=client_secret_file,
        state_file=state_file,
        transport=tf,
        time_fn=clock,
        force=False,
    )
    status, payload = _transport_youtube_json(tf, url, access_token, method=method, body_obj=body_obj)
    if status == 401:
        _clear_token_cache()
        access_token = refresh_access_token(
            client_secret_file=client_secret_file,
            state_file=state_file,
            transport=tf,
            time_fn=clock,
            force=True,
        )
        status, payload = _transport_youtube_json(tf, url, access_token, method=method, body_obj=body_obj)
        if status == 401:
            _mark_reauth_required("http_401_after_refresh", state_file=state_file)
            raise classify_google_api_error(status, payload)

    if status < 200 or status >= 300:
        err = classify_google_api_error(status, payload)
        if err.category == "auth_expired":
            _mark_reauth_required(err.reason or "api_auth_error", state_file=state_file)
        raise err

    return payload


def list_channel_streams(
    *,
    client_secret_file=None,
    state_file=None,
    transport=None,
    time_fn=None,
):
    """認可済みチャンネルの既存ストリーム一覧を取得する（非秘密メタ情報のみ返す）。"""
    _, _, target_state_file = _require_active_state(client_secret_file, state_file)
    clock = time_fn or time.time

    streams = []
    page_token = ""
    seen_tokens = set()
    for _ in range(MAX_STREAM_LIST_PAGES):
        params = {
            "part": "snippet,cdn,status",
            "mine": "true",
            "maxResults": "50",
        }
        if page_token:
            params["pageToken"] = page_token
        query = urllib.parse.urlencode(params)
        resp = _youtube_api_request(
            f"liveStreams?{query}",
            method="GET",
            client_secret_file=client_secret_file,
            state_file=target_state_file,
            transport=transport,
            time_fn=clock,
        )
        items = resp.get("items")
        if isinstance(items, list):
            for item in items:
                if not isinstance(item, dict):
                    continue
                stream_id = str(item.get("id") or "").strip()
                if not stream_id:
                    continue
                snippet = item.get("snippet") if isinstance(item.get("snippet"), dict) else {}
                status_obj = item.get("status") if isinstance(item.get("status"), dict) else {}
                health_obj = (
                    status_obj.get("healthStatus")
                    if isinstance(status_obj.get("healthStatus"), dict)
                    else {}
                )
                streams.append({
                    "stream_id": stream_id,
                    "title": str(snippet.get("title") or "").strip(),
                    "published_at": str(snippet.get("publishedAt") or "").strip(),
                    "stream_status": str(status_obj.get("streamStatus") or "").strip(),
                    "health_status": str(health_obj.get("status") or "").strip(),
                })
        next_token = resp.get("nextPageToken")
        if (
            not isinstance(next_token, str)
            or not next_token.strip()
            or next_token.strip() in seen_tokens
        ):
            break
        page_token = next_token.strip()
        seen_tokens.add(page_token)

    return streams


def _validate_stream_selection(stream_id, title=""):
    """既存ストリーム選択入力を T3 境界チェックで検証・正規化する。"""
    if not isinstance(stream_id, str):
        raise YouTubeLiveApiError("ストリーム ID は文字列で指定してください", category="invalid_input", status_code=400)
    clean_id = stream_id.strip()
    if not clean_id:
        raise YouTubeLiveApiError("ストリームを選択してください", category="invalid_input", status_code=400)
    if len(clean_id) > 256:
        raise YouTubeLiveApiError("ストリーム ID は 256 文字以内で指定してください", category="invalid_input", status_code=400)
    if "<" in clean_id or ">" in clean_id or any(ord(ch) < 32 or ord(ch) == 127 for ch in clean_id):
        raise YouTubeLiveApiError("ストリーム ID に不正な文字が含まれています", category="invalid_input", status_code=400)

    if title is None:
        clean_title = ""
    elif not isinstance(title, str):
        raise YouTubeLiveApiError("ストリームタイトルは文字列で指定してください", category="invalid_input", status_code=400)
    else:
        clean_title = title.strip()
        if len(clean_title) > 200:
            raise YouTubeLiveApiError("ストリームタイトルは 200 文字以内で指定してください", category="invalid_input", status_code=400)
    return clean_id, clean_title


def select_stream(
    stream_id,
    title="",
    *,
    client_secret_file=None,
    state_file=None,
):
    """配信枠に紐づける既存ストリームの ID とタイトルを状態ファイルへ保存する。"""
    clean_id, clean_title = _validate_stream_selection(stream_id, title)
    _, _, target_state_file = _require_active_state(client_secret_file, state_file)
    selected = {
        "stream_id": clean_id,
        "title": clean_title,
    }

    def _save_selected(cur):
        cur["selected_stream"] = selected
        return cur

    _update_state(_save_selected, state_file=target_state_file)
    log_event("youtube-live.stream-selected", {
        "stream_id": clean_id,
        "title": clean_title,
    })
    return dict(selected)


def validate_broadcast_input(
    title,
    description="",
    privacy_status="public",
    category_id=None,
    *,
    privacy_key_present=False,
):
    """枠作成入力を T3 境界チェックで検証・正規化する。"""
    if not isinstance(title, str):
        raise YouTubeLiveApiError("タイトルは文字列で指定してください", category="invalid_input", status_code=400)
    clean_title = title.strip()
    if not clean_title:
        raise YouTubeLiveApiError("タイトルを入力してください", category="invalid_input", status_code=400)
    if len(clean_title) > 100:
        raise YouTubeLiveApiError("タイトルは 100 文字以内で入力してください", category="invalid_input", status_code=400)
    if "<" in clean_title or ">" in clean_title:
        raise YouTubeLiveApiError("タイトルに '<' または '>' は使用できません", category="invalid_input", status_code=400)

    if description is None:
        clean_desc = ""
    elif not isinstance(description, str):
        raise YouTubeLiveApiError("説明は文字列で指定してください", category="invalid_input", status_code=400)
    else:
        clean_desc = description
    if len(clean_desc.encode("utf-8")) > 5000:
        raise YouTubeLiveApiError("説明は UTF-8 で 5000 バイト以内で入力してください", category="invalid_input", status_code=400)

    if privacy_key_present:
        if not isinstance(privacy_status, str) or not privacy_status.strip():
            raise YouTubeLiveApiError("公開範囲の指定が不正です", category="invalid_input", status_code=400)
        clean_privacy = privacy_status.strip().lower()
    else:
        clean_privacy = "public" if privacy_status is None else str(privacy_status).strip().lower()

    if clean_privacy not in ALLOWED_PRIVACY_STATUSES:
        raise YouTubeLiveApiError(
            "公開範囲は public / unlisted / private のいずれかを指定してください",
            category="invalid_input",
            status_code=400,
        )

    if category_id is None:
        clean_category_id = ""
    elif not isinstance(category_id, str):
        raise YouTubeLiveApiError(
            "カテゴリ ID は文字列で指定してください",
            category="invalid_input",
            status_code=400,
            reason="invalid_category_id",
        )
    else:
        clean_category_id = category_id.strip()
        if not clean_category_id:
            raise YouTubeLiveApiError(
                "カテゴリ ID が空です（指定しない場合はキーを省略してください）",
                category="invalid_input",
                status_code=400,
                reason="invalid_category_id",
            )
        if clean_category_id not in ALLOWED_YOUTUBE_CATEGORY_IDS:
            raise YouTubeLiveApiError(
                "指定されたカテゴリ ID は利用できません",
                category="invalid_input",
                status_code=400,
                reason="invalid_category_id",
            )

    return clean_title, clean_desc, clean_privacy, clean_category_id


def _apply_video_category(
    broadcast_id,
    category_id,
    fallback_title,
    fallback_description,
    *,
    client_secret_file=None,
    state_file=None,
    transport=None,
    time_fn=None,
):
    """作成済み配信枠の動画 snippet を読み取り保全しつつ categoryId を更新する (T2)。"""
    video_query = urllib.parse.urlencode({
        "part": "snippet",
        "id": broadcast_id,
    })
    video_list_resp = _youtube_api_request(
        f"videos?{video_query}",
        method="GET",
        client_secret_file=client_secret_file,
        state_file=state_file,
        transport=transport,
        time_fn=time_fn,
    )
    items = video_list_resp.get("items") if isinstance(video_list_resp, dict) else None
    if (
        not isinstance(items, list)
        or not items
        or not isinstance(items[0], dict)
        or not isinstance(items[0].get("snippet"), dict)
    ):
        raise YouTubeLiveApiError(
            "作成した配信枠の動画情報 (snippet) を取得できませんでした",
            category="other",
            status_code=502,
            reason="video_not_found",
        )

    current_snippet = items[0]["snippet"]
    # 読み取り専用フィールド (publishedAt / thumbnails / localized 等) を除いた書き込み可能項目のみ保全する
    update_snippet = {
        "title": (
            current_snippet["title"]
            if isinstance(current_snippet.get("title"), str) and current_snippet["title"].strip()
            else fallback_title
        ),
        "description": (
            current_snippet["description"]
            if isinstance(current_snippet.get("description"), str)
            else fallback_description
        ),
        "categoryId": category_id,
    }
    if isinstance(current_snippet.get("tags"), list):
        update_snippet["tags"] = list(current_snippet["tags"])
    for lang_key in ("defaultLanguage", "defaultAudioLanguage"):
        lang_val = current_snippet.get(lang_key)
        if isinstance(lang_val, str) and lang_val.strip():
            update_snippet[lang_key] = lang_val

    _youtube_api_request(
        "videos?part=snippet",
        method="PUT",
        body_obj={
            "id": broadcast_id,
            "snippet": update_snippet,
        },
        client_secret_file=client_secret_file,
        state_file=state_file,
        transport=transport,
        time_fn=time_fn,
    )


def create_and_bind_broadcast(
    title,
    description="",
    privacy_status="public",
    category_id=None,
    *,
    privacy_key_present=False,
    client_secret_file=None,
    state_file=None,
    transport=None,
    time_fn=None,
):
    """配信枠を作成 (liveBroadcasts.insert) し、選択済み既存ストリームに紐づける (liveBroadcasts.bind)。

    category_id が指定された場合は videos.list -> videos.update で動画カテゴリを設定する。
    カテゴリ設定に失敗しても例外を投げず、warnings を付与して枠作成成功として返す。
    """
    clean_title, clean_desc, clean_privacy, clean_category_id = validate_broadcast_input(
        title,
        description,
        privacy_status,
        category_id,
        privacy_key_present=privacy_key_present,
    )
    clock = time_fn or time.time
    _, state, target_state_file = _require_active_state(client_secret_file, state_file)

    selected = state.get("selected_stream")
    stream_id = (
        selected.get("stream_id", "").strip()
        if isinstance(selected, dict) and isinstance(selected.get("stream_id"), str)
        else ""
    )
    if not stream_id:
        raise YouTubeLiveApiError(
            "紐付け先の既存ストリームが未選択です。管理ページでストリーム一覧を取得して選択してください。",
            category="invalid_input",
            status_code=400,
            reason="stream_not_selected",
        )

    now_ts = clock()
    scheduled_start = _now_iso(now_ts + BROADCAST_START_OFFSET_SEC)
    insert_payload = {
        "snippet": {
            "title": clean_title,
            "description": clean_desc,
            "scheduledStartTime": scheduled_start,
        },
        "contentDetails": {
            "enableAutoStart": True,
            "enableAutoStop": True,
        },
        "status": {
            "privacyStatus": clean_privacy,
            "selfDeclaredMadeForKids": False,
        },
    }
    insert_resp = _youtube_api_request(
        "liveBroadcasts?part=snippet,contentDetails,status",
        method="POST",
        body_obj=insert_payload,
        client_secret_file=client_secret_file,
        state_file=target_state_file,
        transport=transport,
        time_fn=clock,
    )

    broadcast_id = str(insert_resp.get("id") or "").strip()
    if not broadcast_id:
        raise YouTubeLiveApiError(
            "YouTube API から配信枠 ID を取得できませんでした",
            category="other",
            status_code=502,
            reason="missing_broadcast_id",
        )

    bind_query = urllib.parse.urlencode({
        "id": broadcast_id,
        "streamId": stream_id,
        "part": "id,snippet,contentDetails,status",
    })
    bind_resp = _youtube_api_request(
        f"liveBroadcasts/bind?{bind_query}",
        method="POST",
        body_obj=None,
        client_secret_file=client_secret_file,
        state_file=target_state_file,
        transport=transport,
        time_fn=clock,
    )

    bind_snippet = bind_resp.get("snippet") if isinstance(bind_resp.get("snippet"), dict) else {}
    bind_status = bind_resp.get("status") if isinstance(bind_resp.get("status"), dict) else {}
    insert_status = insert_resp.get("status") if isinstance(insert_resp.get("status"), dict) else {}

    resolved_title = str(bind_snippet.get("title") or clean_title).strip()
    resolved_description = str(
        bind_snippet.get("description") if "description" in bind_snippet else clean_desc
    )

    applied_category_id = ""
    applied_category_title = ""
    category_applied = None
    warnings = []
    if clean_category_id:
        try:
            _apply_video_category(
                broadcast_id,
                clean_category_id,
                resolved_title,
                resolved_description,
                client_secret_file=client_secret_file,
                state_file=target_state_file,
                transport=transport,
                time_fn=clock,
            )
            applied_category_id = clean_category_id
            applied_category_title = YOUTUBE_CATEGORY_TITLES[clean_category_id]
            category_applied = True
        except Exception as exc:
            category_applied = False
            if isinstance(exc, YouTubeLiveApiError):
                err_category = exc.category
                err_label = exc.label
                err_reason = exc.reason or exc.category
                err_detail = exc.message
            else:
                err_category = "other"
                err_label = ERROR_CATEGORY_LABELS["other"]
                err_reason = type(exc).__name__
                err_detail = type(exc).__name__
            warnings.append({
                "code": "category_update_failed",
                "error_category": err_category,
                "error_label": err_label,
                "reason": err_reason,
                "message": (
                    "配信枠の作成は完了しましたが、カテゴリの設定に失敗しました"
                    f"（YouTube Studio から手動で設定してください）: {err_detail}"
                ),
            })
            log_event("youtube-live.broadcast-category-failed", {
                "broadcast_id": broadcast_id,
                "requested_category_id": clean_category_id,
                "error_category": err_category,
                "reason": err_reason,
            })

    last_broadcast = {
        "broadcast_id": broadcast_id,
        "title": resolved_title,
        "description": resolved_description,
        "privacy_status": str(bind_status.get("privacyStatus") or clean_privacy).strip(),
        "watch_url": f"{YOUTUBE_WATCH_URL_PREFIX}{broadcast_id}",
        "life_cycle_status": str(
            bind_status.get("lifeCycleStatus") or insert_status.get("lifeCycleStatus") or "ready"
        ).strip(),
        "scheduled_start_time": str(bind_snippet.get("scheduledStartTime") or scheduled_start).strip(),
        "stream_id": stream_id,
        "category_id": applied_category_id,
        "category_title": applied_category_title,
        "category_applied": category_applied,
        "created_at": _now_iso(clock()),
    }

    def _save_broadcast(cur):
        cur["last_broadcast"] = last_broadcast
        return cur

    _update_state(_save_broadcast, state_file=target_state_file)
    log_event("youtube-live.broadcast-created", {
        "broadcast_id": broadcast_id,
        "privacy_status": last_broadcast["privacy_status"],
        "stream_id": stream_id,
        "category_id": applied_category_id,
        "category_applied": category_applied,
    })
    result = dict(last_broadcast)
    result["warnings"] = warnings
    return result

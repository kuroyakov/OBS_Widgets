"""
ツイキャス（TwitCasting）公式 API v2 コメント取得モジュール (server/twitcasting_chat.py)
- OAuth 2.0 Authorization Code Grant の認可 URL 生成・トークン交換・verify_credentials
- バックグラウンドワーカースレッドでの配信検出 (current_live) とコメントポーリング (comments)
- 配信枠の開始・切替・終了境界を feed_log (kind="movie") へ記録
- Viewer 初回ロード/リロード時 (since_seq < 0) の過去ログスキップ対応
- テスト発火用生コメント重複注入 (inject_test_comment_event)
"""

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from .config import PORT, SSL_CONTEXT, load_twitch_config
from .feed_log import record_events as feed_log_record_events

TWITCASTING_API_BASE = "https://apiv2.twitcasting.tv"
TWITCASTING_OAUTH_AUTHORIZE_URL = f"{TWITCASTING_API_BASE}/oauth2/authorize"
TWITCASTING_OAUTH_TOKEN_URL = f"{TWITCASTING_API_BASE}/oauth2/access_token"
TWITCASTING_API_VERSION = "2.0"

REQUEST_TIMEOUT_SEC = 8
ACTIVE_CLIENT_TTL_SEC = 30.0
OFFLINE_POLL_INTERVAL_SEC = 15.0
LIVE_COMMENT_POLL_INTERVAL_SEC = 5.0
LIVE_STATUS_CHECK_INTERVAL_SEC = 30.0
NEW_MOVIE_CAPTURE_WINDOW_SEC = 60.0
TOKEN_EXPIRING_SOON_SEC = 14 * 24 * 3600
DEFAULT_TOKEN_EXPIRES_IN_SEC = 15552000  # 180 days
RATE_LIMIT_REMAINING_THRESHOLD = 5
ERROR_BACKOFF_SEC = 60.0


class TwitCastingApiError(Exception):
    """ツイキャス API 呼び出しエラー。"""

    def __init__(self, message, status_code=500, error_code=None):
        super().__init__(message)
        self.message = str(message)
        self.status_code = int(status_code)
        self.error_code = error_code


def validate_twitcasting_user_id(user_id):
    """twitcasting_user_id (screen_id または user_id) を検証する。

    空文字は未設定として "" を返す。空白文字やパス区切り・クエリ・フラグメント・
    パストラバーサル ("..")・制御文字を含む場合は ValueError を送出する。
    """
    if not isinstance(user_id, str):
        raise ValueError("twitcasting_user_id は文字列で指定してください")
    raw = user_id.strip()
    if not raw:
        return ""
    if len(raw) > 128:
        raise ValueError("twitcasting_user_id が長すぎます (128文字以内)")
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw):
        raise ValueError("twitcasting_user_id に空白や制御文字は指定できません")
    if any(bad in raw for bad in ("/", "\\", "?", "#", "..")):
        raise ValueError("twitcasting_user_id に不正な文字 (/ ? # \\ ..) が含まれています")
    return raw


def build_twitcasting_redirect_uri(port=None):
    """ツイキャス OAuth のコールバック URL を統一形式で返す。"""
    p = PORT if port is None else int(port)
    return f"http://localhost:{p}/api/twitcasting/callback"


def build_twitcasting_authorization_url(client_id, state):
    """ツイキャス OAuth 2.0 認可 URL を構築する。"""
    cid = str(client_id or "").strip()
    if not cid:
        raise ValueError("twitcasting_client_id が未設定です")
    params = urllib.parse.urlencode({
        "client_id": cid,
        "response_type": "code",
        "state": str(state or ""),
    })
    return f"{TWITCASTING_OAUTH_AUTHORIZE_URL}?{params}"


def _parse_json_bytes(raw_bytes):
    if not raw_bytes:
        return {}
    try:
        data = json.loads(raw_bytes.decode("utf-8", errors="replace"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def exchange_twitcasting_code(code, client_id, client_secret, redirect_uri):
    """認可コードをアクセストークンへ交換する (POST /oauth2/access_token)。"""
    body = urllib.parse.urlencode({
        "code": str(code or ""),
        "grant_type": "authorization_code",
        "client_id": str(client_id or "").strip(),
        "client_secret": str(client_secret or "").strip(),
        "redirect_uri": str(redirect_uri or "").strip(),
    }).encode("utf-8")
    req = urllib.request.Request(
        TWITCASTING_OAUTH_TOKEN_URL,
        data=body,
        headers={
            "X-Api-Version": TWITCASTING_API_VERSION,
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, context=SSL_CONTEXT, timeout=REQUEST_TIMEOUT_SEC) as resp:
            data = _parse_json_bytes(resp.read())
    except urllib.error.HTTPError as exc:
        err_data = _parse_json_bytes(exc.read())
        err_obj = err_data.get("error") if isinstance(err_data.get("error"), dict) else {}
        err_msg = err_obj.get("message") or err_data.get("error_description") or f"HTTP {exc.code}"
        raise TwitCastingApiError(
            f"トークン交換に失敗しました: {err_msg}",
            status_code=exc.code,
            error_code=err_obj.get("code"),
        ) from exc
    except Exception as exc:
        raise TwitCastingApiError(f"ツイキャス認証サーバーへの接続に失敗しました: {exc}", status_code=502) from exc

    access_token = str(data.get("access_token") or "").strip()
    if not access_token:
        raise TwitCastingApiError("トークン応答に access_token が含まれていません", status_code=502)

    try:
        expires_in = int(data.get("expires_in") or DEFAULT_TOKEN_EXPIRES_IN_SEC)
    except (TypeError, ValueError):
        expires_in = DEFAULT_TOKEN_EXPIRES_IN_SEC
    if expires_in <= 0:
        expires_in = DEFAULT_TOKEN_EXPIRES_IN_SEC

    return {
        "access_token": access_token,
        "expires_in": expires_in,
        "token_type": str(data.get("token_type") or "Bearer"),
    }


def verify_twitcasting_credentials(access_token):
    """アクセストークンを検証しユーザー情報を取得する (GET /verify_credentials)。"""
    token = str(access_token or "").strip()
    if not token:
        raise TwitCastingApiError("access_token が空です", status_code=401)
    req = urllib.request.Request(
        f"{TWITCASTING_API_BASE}/verify_credentials",
        headers={
            "X-Api-Version": TWITCASTING_API_VERSION,
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, context=SSL_CONTEXT, timeout=REQUEST_TIMEOUT_SEC) as resp:
            return _parse_json_bytes(resp.read())
    except urllib.error.HTTPError as exc:
        err_data = _parse_json_bytes(exc.read())
        err_obj = err_data.get("error") if isinstance(err_data.get("error"), dict) else {}
        err_msg = err_obj.get("message") or f"HTTP {exc.code}"
        raise TwitCastingApiError(
            f"ユーザー検証に失敗しました: {err_msg}",
            status_code=exc.code,
            error_code=err_obj.get("code"),
        ) from exc
    except Exception as exc:
        raise TwitCastingApiError(f"ユーザー検証の通信に失敗しました: {exc}", status_code=502) from exc


def test_twitcasting_connection(config=None, verify_fn=None):
    """ツイキャス連携の段階状態と API 疎通結果を T6 分類付きで返す（秘密情報は含めない）。"""
    cfg = load_twitch_config() if config is None else config
    client_id = str(cfg.get("twitcasting_client_id") or "").strip()
    client_secret = str(cfg.get("twitcasting_client_secret") or "").strip()
    access_token = str(cfg.get("twitcasting_access_token") or "").strip()
    user_id = str(cfg.get("twitcasting_user_id") or "").strip()

    stages = {
        "credentials_configured": bool(client_id and client_secret),
        "has_client_secret": bool(client_secret),
        "oauth_authorized": bool(access_token),
        "api_ok": False,
    }

    if not client_id or not client_secret:
        return {
            "status": "ok",
            "platform": "twitcasting",
            "ok": False,
            "stages": stages,
            "error_category": "unconfigured",
            "error_label": "未設定",
            "transient": False,
            "message": "ツイキャスの Client ID / Client Secret が未設定です。手順に沿って入力・保存してください。",
            "user": None,
        }

    if not access_token:
        return {
            "status": "ok",
            "platform": "twitcasting",
            "ok": False,
            "stages": stages,
            "error_category": "unauthorized",
            "error_label": "未認可",
            "transient": False,
            "message": "ツイキャスの OAuth 認可が未完了です。「ツイキャス認可を開始」ボタンから認可してください。",
            "user": None,
        }

    verifier = verify_twitcasting_credentials if verify_fn is None else verify_fn
    try:
        verify_data = verifier(access_token)
    except TwitCastingApiError as exc:
        code = int(exc.status_code)
        if code == 401:
            stages["oauth_authorized"] = False
            return {
                "status": "ok",
                "platform": "twitcasting",
                "ok": False,
                "stages": stages,
                "error_category": "auth_error",
                "error_label": "認可エラー",
                "transient": False,
                "message": "ツイキャスのアクセストークンが無効または期限切れです。「ツイキャス認可を開始」から再認可してください。",
                "user": None,
            }
        if code == 403:
            return {
                "status": "ok",
                "platform": "twitcasting",
                "ok": False,
                "stages": stages,
                "error_category": "insufficient_scope",
                "error_label": "権限不足",
                "transient": False,
                "message": "ツイキャス API の権限が不足しています。アプリ設定を確認して再認可してください。",
                "user": None,
            }
        if code == 429 or code >= 500:
            return {
                "status": "ok",
                "platform": "twitcasting",
                "ok": False,
                "stages": stages,
                "error_category": "network_error",
                "error_label": "ネットワーク・一時障害",
                "transient": True,
                "message": f"ツイキャス API への接続で一時的な障害が発生しました (HTTP {code})。時間をおいて再試行してください（設定は保持されています）。",
                "user": None,
            }
        return {
            "status": "ok",
            "platform": "twitcasting",
            "ok": False,
            "stages": stages,
            "error_category": "api_error",
            "error_label": "APIエラー",
            "transient": False,
            "message": f"ツイキャス API の応答エラーです (HTTP {code})。",
            "user": None,
        }
    except Exception:
        return {
            "status": "ok",
            "platform": "twitcasting",
            "ok": False,
            "stages": stages,
            "error_category": "network_error",
            "error_label": "ネットワークエラー",
            "transient": True,
            "message": "ツイキャス API に接続できませんでした。ネットワーク接続を確認し、時間をおいて再試行してください。",
            "user": None,
        }

    user_obj = verify_data.get("user") if isinstance(verify_data, dict) and isinstance(verify_data.get("user"), dict) else {}
    screen_id = str(user_obj.get("screen_id") or user_id or "").strip()
    name = str(user_obj.get("name") or "").strip()
    stages["api_ok"] = True
    who = f"（{name} / {screen_id}）" if (name and screen_id) else (f"（{name or screen_id}）" if (name or screen_id) else "")
    return {
        "status": "ok",
        "platform": "twitcasting",
        "ok": True,
        "stages": stages,
        "error_category": "",
        "error_label": "",
        "transient": False,
        "message": f"API 疎通 OK{who}",
        "user": {
            "screen_id": screen_id,
            "name": name,
        },
    }


def _sanitize_image_url(url):
    if not isinstance(url, str):
        return ""
    s = url.strip()
    if s.lower().startswith(("http://", "https://")):
        return s
    return ""


def _comment_id_sort_key(cid):
    s = str(cid or "").strip()
    if s.isascii() and s.isdigit():
        return (1, int(s), s)
    return (0, 0, s)


class TwitCastingChatManager:
    def __init__(self, start_worker=True):
        self.lock = threading.Lock()
        self.status = "idle"          # idle | unconfigured | disabled | offline | live | auth_error | error
        self.movie_id = ""
        self.stream_title = ""
        self.last_comment_id = ""
        self.is_first_fetch = True
        self.last_client_poll_ts = 0.0
        self.last_live_check_ts = 0.0
        self.last_comment_poll_ts = 0.0
        self.rate_limit_reset_ts = 0.0
        self.error_backoff_until_ts = 0.0
        self.generation = 0
        self.seq = 0
        self.events = []              # 最大100件のリングバッファ
        self.seen_ids = set()
        self.seen_order = []          # 最大500件 FIFO
        self.error_msg = ""
        self.current_target_key = ""
        self._thread = None
        if start_worker:
            self._thread = threading.Thread(target=self._worker_loop, daemon=True)
            self._thread.start()

    def touch_client_poll(self, since_seq=0, config=None):
        cfg = load_twitch_config() if config is None else config
        vs = cfg.get("viewer_settings") or {}
        tc_enabled = vs.get("twitcasting_enabled") is not False
        access_token = str(cfg.get("twitcasting_access_token") or "").strip()
        user_id = str(cfg.get("twitcasting_user_id") or "").strip()
        has_client_creds = bool(
            str(cfg.get("twitcasting_client_id") or "").strip()
            and str(cfg.get("twitcasting_client_secret") or "").strip()
        )
        configured = bool(access_token and user_id)
        raw_expires = cfg.get("twitcasting_token_expires_at")
        if isinstance(raw_expires, bool) or raw_expires is None:
            token_expires_at = 0
        else:
            try:
                token_expires_at = int(raw_expires)
            except (TypeError, ValueError):
                token_expires_at = 0

        now = time.time()
        token_expiring_soon = bool(
            access_token
            and token_expires_at > 0
            and (token_expires_at - now) <= TOKEN_EXPIRING_SOON_SEC
        )

        with self.lock:
            self.last_client_poll_ts = now
            if since_seq < 0:
                new_events = []
            else:
                new_events = [ev for ev in self.events if ev["seq"] > since_seq]

            status = self.status
            if not tc_enabled:
                status = "disabled"
            elif not configured and status in ("idle", "offline"):
                status = "unconfigured"

            return {
                "status": status,
                "movie_id": self.movie_id,
                "stream_title": self.stream_title,
                "twitcasting_user_id": user_id,
                "configured": configured,
                "has_client_credentials": has_client_creds,
                "token_expires_at": token_expires_at,
                "token_expiring_soon": token_expiring_soon,
                "latest_seq": self.seq,
                "events": new_events,
                "error": self.error_msg,
            }

    def force_reconnect(self):
        with self.lock:
            self.generation += 1
            self.movie_id = ""
            self.stream_title = ""
            self.last_comment_id = ""
            self.is_first_fetch = True
            self.status = "idle"
            self.last_live_check_ts = 0.0
            self.last_comment_poll_ts = 0.0
            self.rate_limit_reset_ts = 0.0
            self.error_backoff_until_ts = 0.0
            self.error_msg = ""
            self.events.clear()

    def _mark_seen(self, item_id, expected_gen=None):
        """item_id を既読登録する。既に既読なら True、未読なら False を返す。

        expected_gen 指定時に世代が不一致なら副作用を起こさず None を返す。
        """
        if not item_id:
            return False
        with self.lock:
            if expected_gen is not None and expected_gen != self.generation:
                return None
            if item_id in self.seen_ids:
                return True
            self.seen_ids.add(item_id)
            self.seen_order.append(item_id)
            if len(self.seen_order) > 500:
                oldest = self.seen_order.pop(0)
                self.seen_ids.discard(oldest)
            return False

    def _append_event(self, payload, expected_gen=None):
        with self.lock:
            if expected_gen is not None and expected_gen != self.generation:
                return False
            self.seq += 1
            ev = dict(payload)
            ev["seq"] = self.seq
            self.events.append(ev)
            if len(self.events) > 100:
                self.events = self.events[-100:]
            return True

    def _record_movie_boundary(self, event, movie_id, prev_movie_id="", title=""):
        rec = {
            "kind": "movie",
            "platform": "twitcasting",
            "event": str(event),
            "movie_id": str(movie_id or ""),
        }
        if prev_movie_id:
            rec["prev_movie_id"] = str(prev_movie_id)
        if title:
            rec["title"] = str(title)
        try:
            feed_log_record_events([rec])
        except Exception:
            pass

    def _ingest_comments(self, comments, movie_id="", first_fetch=False, expected_gen=None):
        """TwitCasting API v2 の comments 配列（降順）を昇順化してイベントキューへ追加する。"""
        added_count = 0
        max_id = ""
        for comment in reversed(comments or []):
            if expected_gen is not None:
                with self.lock:
                    if expected_gen != self.generation:
                        return added_count, max_id
            if not isinstance(comment, dict):
                continue
            comment_id = str(comment.get("id") or "").strip()
            if not comment_id:
                continue
            if not max_id or _comment_id_sort_key(comment_id) > _comment_id_sort_key(max_id):
                max_id = comment_id
            seen_result = self._mark_seen(comment_id, expected_gen=expected_gen)
            if seen_result is None:
                return added_count, max_id
            if seen_result or first_fetch:
                continue
            raw_text = str(comment.get("message") or "").strip()
            if not raw_text:
                continue
            from_user = comment.get("from_user") if isinstance(comment.get("from_user"), dict) else {}
            user_name = str(from_user.get("name") or "").strip() or "ツイキャスユーザー"
            user_id = str(from_user.get("id") or "").strip()
            screen_id = str(from_user.get("screen_id") or "").strip()
            avatar_url = _sanitize_image_url(from_user.get("image") or "")

            appended = self._append_event({
                "event_type": "chat",
                "platform": "twitcasting",
                "messageId": f"tc-{comment_id}",
                "movieId": str(movie_id or ""),
                "userId": user_id,
                "userLogin": screen_id or user_id,
                "userName": user_name,
                "userColor": "#38bdf8",
                "avatarUrl": avatar_url,
                "badges": [],
                "fragments": [{"type": "text", "text": raw_text}],
                "rawText": raw_text,
            }, expected_gen=expected_gen)
            if not appended:
                return added_count, max_id
            added_count += 1
        return added_count, max_id

    def inject_test_comment_event(self, kind):
        """テスト発火用: 生のツイキャス API v2 コメント JSON を3重重複注入して重複排除を検証する。"""
        ts_id = str(int(time.time() * 1000))
        if kind == "tc-jp-chat":
            raw_comment = {
                "id": ts_id,
                "message": "ツイキャスから観てます！音も映像もバッチリです！",
                "from_user": {
                    "id": "tc_test_user_jp",
                    "screen_id": "sample_listener_tc",
                    "name": "サンプルリスナーTC",
                    "image": "https://images.unsplash.com/photo-1535713875002-d1d0cf377fde?auto=format&fit=crop&w=80&q=80",
                },
                "created": int(time.time()),
            }
        elif kind == "tc-en-chat":
            raw_comment = {
                "id": ts_id,
                "message": "Watching from TwitCasting! Great stream today!",
                "from_user": {
                    "id": "tc_test_user_en",
                    "screen_id": "alex_from_tc",
                    "name": "Alex_From_TC",
                    "image": "https://images.unsplash.com/photo-1570295999919-56ceb5ecca61?auto=format&fit=crop&w=80&q=80",
                },
                "created": int(time.time()),
            }
        else:
            return {"added": 0, "simulated_raw_count": 0, "duplicates_blocked": 0, "latest_seq": self.seq}

        duplicate_comments = [raw_comment, raw_comment, raw_comment]
        added, _ = self._ingest_comments(duplicate_comments, movie_id="test_movie_tc", first_fetch=False)
        return {
            "added": added,
            "simulated_raw_count": len(duplicate_comments),
            "duplicates_blocked": len(duplicate_comments) - added,
            "latest_seq": self.seq,
        }

    def _api_get(self, path, access_token):
        url = f"{TWITCASTING_API_BASE}{path}"
        req = urllib.request.Request(
            url,
            headers={
                "X-Api-Version": TWITCASTING_API_VERSION,
                "Authorization": f"Bearer {access_token}",
                "Accept": "application/json",
            },
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, context=SSL_CONTEXT, timeout=REQUEST_TIMEOUT_SEC) as resp:
                headers = {k.lower(): v for k, v in resp.headers.items()}
                return resp.status, _parse_json_bytes(resp.read()), headers
        except urllib.error.HTTPError as exc:
            headers = {k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])}
            return exc.code, _parse_json_bytes(exc.read()), headers

    def _apply_rate_limit_headers(self, headers, force_backoff=False, expected_gen=None):
        now = time.time()
        remaining = None
        reset_ts = None
        try:
            if "x-ratelimit-remaining" in headers:
                remaining = int(headers["x-ratelimit-remaining"])
        except (TypeError, ValueError):
            remaining = None
        try:
            if "x-ratelimit-reset" in headers:
                reset_ts = float(headers["x-ratelimit-reset"])
        except (TypeError, ValueError):
            reset_ts = None

        if force_backoff or (remaining is not None and remaining <= RATE_LIMIT_REMAINING_THRESHOLD):
            if reset_ts is not None and reset_ts > now:
                target = min(reset_ts, now + 120.0)
            else:
                target = now + 60.0
            with self.lock:
                if expected_gen is not None and expected_gen != self.generation:
                    return
                self.rate_limit_reset_ts = max(self.rate_limit_reset_ts, target)

    def _handle_api_error(self, status_code, data, headers, gen):
        err_obj = data.get("error") if isinstance(data.get("error"), dict) else {}
        err_code = err_obj.get("code")
        err_message = str(err_obj.get("message") or "").strip()

        if status_code == 401 or err_code == 1000:
            with self.lock:
                if gen != self.generation:
                    return
                self.status = "auth_error"
                self.error_msg = "ツイキャスのアクセストークンが無効または期限切れです。管理ページから再認可してください。"
            return

        if status_code == 403 and err_code == 2000:
            self._apply_rate_limit_headers(headers, force_backoff=True, expected_gen=gen)
            with self.lock:
                if gen != self.generation:
                    return
                self.error_msg = "ツイキャス API のレート制限に到達したため一時待機中です"
            return

        if status_code == 403 and err_code in (2001, 2002):
            with self.lock:
                if gen != self.generation:
                    return
                self.status = "error"
                if err_code == 2001:
                    self.error_msg = "ツイキャスアプリが無効化されています (code 2001)"
                else:
                    self.error_msg = "合言葉配信・保護配信のコメント取得には対応していません (code 2002)"
                self.error_backoff_until_ts = time.time() + ERROR_BACKOFF_SEC
            return

        # 5xx やその他の一時エラーは再試行を継続（auth_error にしない）
        if status_code >= 500 or status_code == 429:
            self._apply_rate_limit_headers(headers, force_backoff=(status_code == 429), expected_gen=gen)
            with self.lock:
                if gen != self.generation:
                    return
                self.error_msg = f"ツイキャス API 一時エラー (HTTP {status_code})"
            return

        with self.lock:
            if gen != self.generation:
                return
            self.status = "error"
            self.error_msg = f"ツイキャス API エラー (HTTP {status_code}: {err_message or 'unknown'})"
            self.error_backoff_until_ts = time.time() + ERROR_BACKOFF_SEC

    def _transition_to_offline(self, gen):
        prev_movie_id = ""
        with self.lock:
            if gen != self.generation:
                return
            prev_movie_id = self.movie_id
            self.movie_id = ""
            self.stream_title = ""
            self.last_comment_id = ""
            self.is_first_fetch = True
            self.status = "offline"
            self.error_msg = ""
        # error / auth_error 経由であっても未クローズの prev_movie_id があれば end 境界を記録する
        if prev_movie_id:
            self._record_movie_boundary("end", prev_movie_id)

    def _check_current_live(self, user_id, access_token, gen):
        encoded_uid = urllib.parse.quote(user_id, safe="")
        path = f"/users/{encoded_uid}/current_live"
        try:
            status_code, data, headers = self._api_get(path, access_token)
        except Exception as exc:
            with self.lock:
                if gen != self.generation:
                    return False
                self.error_msg = f"ツイキャス接続エラー: {exc}"
            return False

        self._apply_rate_limit_headers(headers, expected_gen=gen)

        if status_code == 404:
            self._transition_to_offline(gen)
            return False

        if status_code != 200:
            self._handle_api_error(status_code, data, headers, gen)
            return False

        movie = data.get("movie") if isinstance(data.get("movie"), dict) else {}
        is_live = bool(movie.get("is_live"))
        is_protected = bool(movie.get("is_protected"))
        new_movie_id = str(movie.get("id") or "").strip()
        new_title = str(movie.get("title") or "").strip()
        movie_created = movie.get("created")

        if not is_live or not new_movie_id:
            self._transition_to_offline(gen)
            return False

        if is_protected:
            prev_movie_id = ""
            with self.lock:
                if gen != self.generation:
                    return False
                prev_movie_id = self.movie_id
                self.movie_id = ""
                self.stream_title = ""
                self.last_comment_id = ""
                self.is_first_fetch = True
                self.status = "error"
                self.error_msg = "合言葉配信・保護配信のコメント取得には対応していません (is_protected)"
                self.error_backoff_until_ts = time.time() + ERROR_BACKOFF_SEC
            if prev_movie_id:
                self._record_movie_boundary("end", prev_movie_id)
            return False

        now = time.time()
        is_recent_movie = (
            isinstance(movie_created, (int, float))
            and (now - float(movie_created)) <= NEW_MOVIE_CAPTURE_WINDOW_SEC
        )

        boundary_to_record = None
        should_immediate_poll = False

        with self.lock:
            if gen != self.generation:
                return False
            prev_status = self.status
            prev_movie_id = self.movie_id

            if not prev_movie_id:
                self.movie_id = new_movie_id
                self.stream_title = new_title
                self.last_comment_id = ""
                # offline -> live 直後で movie.created が60秒以内の新規枠は最初から取り込む
                self.is_first_fetch = not (prev_status == "offline" and is_recent_movie)
                self.status = "live"
                self.error_msg = ""
                boundary_to_record = ("start", new_movie_id, "", new_title)
                should_immediate_poll = True
            elif new_movie_id != prev_movie_id:
                # 配信枠切替（30分枠更新・error 経由での別枠遷移等）: last_comment_id リセット、seen_ids は維持
                self.movie_id = new_movie_id
                self.stream_title = new_title
                self.last_comment_id = ""
                self.is_first_fetch = not is_recent_movie
                self.status = "live"
                self.error_msg = ""
                boundary_to_record = ("switch", new_movie_id, prev_movie_id, new_title)
                should_immediate_poll = True
            else:
                # 同一 movie_id への継続／error からの復帰: start を重複記録しない
                self.status = "live"
                self.stream_title = new_title
                self.error_msg = ""
                should_immediate_poll = prev_status != "live"

        if boundary_to_record is not None:
            self._record_movie_boundary(*boundary_to_record)
        return should_immediate_poll

    def _poll_comments(self, movie_id, access_token, gen):
        with self.lock:
            if gen != self.generation or self.status != "live" or self.movie_id != movie_id:
                return False
            slice_id = self.last_comment_id
            first_fetch = self.is_first_fetch

        encoded_mid = urllib.parse.quote(movie_id, safe="")
        query_params = {"limit": "50"}
        if slice_id:
            query_params["slice_id"] = slice_id
        path = f"/movies/{encoded_mid}/comments?{urllib.parse.urlencode(query_params)}"

        try:
            status_code, data, headers = self._api_get(path, access_token)
        except Exception as exc:
            with self.lock:
                if gen != self.generation:
                    return False
                self.error_msg = f"ツイキャスコメント取得エラー: {exc}"
            return False

        self._apply_rate_limit_headers(headers, expected_gen=gen)

        if status_code == 404:
            self._transition_to_offline(gen)
            return False

        if status_code != 200:
            self._handle_api_error(status_code, data, headers, gen)
            return False

        with self.lock:
            if gen != self.generation or self.movie_id != movie_id:
                return False

        comments = data.get("comments") if isinstance(data.get("comments"), list) else []
        _, max_id = self._ingest_comments(
            comments,
            movie_id=movie_id,
            first_fetch=first_fetch,
            expected_gen=gen,
        )

        with self.lock:
            if gen != self.generation or self.movie_id != movie_id:
                return False
            if max_id:
                if not self.last_comment_id or _comment_id_sort_key(max_id) > _comment_id_sort_key(self.last_comment_id):
                    self.last_comment_id = max_id
            self.is_first_fetch = False
            self.error_msg = ""
        return True

    def _worker_step(self, now=None):
        """1回分のワーカー処理を実行し、推奨スリープ秒数を返す。"""
        now = time.time() if now is None else now
        with self.lock:
            active_client = (now - self.last_client_poll_ts) <= ACTIVE_CLIENT_TTL_SEC
        if not active_client:
            return 2.0

        config = load_twitch_config()
        vs = config.get("viewer_settings") or {}
        if vs.get("twitcasting_enabled") is False:
            with self.lock:
                self.status = "disabled"
                self.movie_id = ""
                self.stream_title = ""
                self.last_comment_id = ""
                self.error_msg = ""
            return 3.0

        access_token = str(config.get("twitcasting_access_token") or "").strip()
        raw_user_id = str(config.get("twitcasting_user_id") or "").strip()
        if not access_token or not raw_user_id:
            with self.lock:
                self.status = "unconfigured"
                self.movie_id = ""
                self.stream_title = ""
                self.last_comment_id = ""
                self.error_msg = ""
            return 3.0

        try:
            user_id = validate_twitcasting_user_id(raw_user_id)
        except ValueError as exc:
            with self.lock:
                self.status = "error"
                self.error_msg = f"ツイキャス設定エラー: {exc}"
            return 10.0

        target_key = f"{user_id}|{access_token}"
        with self.lock:
            if target_key != self.current_target_key:
                self.current_target_key = target_key
                self.generation += 1
                self.status = "idle"
                self.movie_id = ""
                self.stream_title = ""
                self.last_comment_id = ""
                self.is_first_fetch = True
                self.last_live_check_ts = 0.0
                self.last_comment_poll_ts = 0.0
                self.rate_limit_reset_ts = 0.0
                self.error_backoff_until_ts = 0.0
                self.error_msg = ""

            status = self.status
            gen = self.generation
            movie_id = self.movie_id
            last_live_check = self.last_live_check_ts
            last_comment_poll = self.last_comment_poll_ts
            rate_limit_reset = self.rate_limit_reset_ts
            error_backoff = self.error_backoff_until_ts

        if status == "auth_error":
            return 5.0

        if now < rate_limit_reset or now < error_backoff:
            return 2.0

        if status != "live":
            if (now - last_live_check) < OFFLINE_POLL_INTERVAL_SEC:
                return 1.5
            with self.lock:
                self.last_live_check_ts = now
            should_poll = self._check_current_live(user_id, access_token, gen)
            if should_poll:
                with self.lock:
                    cur_mid = self.movie_id
                    cur_gen = self.generation
                    self.last_comment_poll_ts = now
                if cur_mid and cur_gen == gen:
                    self._poll_comments(cur_mid, access_token, gen)
            return 1.5

        # status == "live"
        if (now - last_live_check) >= LIVE_STATUS_CHECK_INTERVAL_SEC:
            with self.lock:
                self.last_live_check_ts = now
            should_poll = self._check_current_live(user_id, access_token, gen)
            with self.lock:
                status = self.status
                movie_id = self.movie_id
            if status != "live" or not movie_id:
                return 1.5
            if should_poll:
                with self.lock:
                    self.last_comment_poll_ts = now
                self._poll_comments(movie_id, access_token, gen)
                return 1.0

        if (now - last_comment_poll) >= LIVE_COMMENT_POLL_INTERVAL_SEC:
            with self.lock:
                self.last_comment_poll_ts = now
            self._poll_comments(movie_id, access_token, gen)

        return 1.0

    def _worker_loop(self):
        while True:
            try:
                sleep_sec = self._worker_step()
                time.sleep(sleep_sec)
            except Exception as e:
                print(f"TwitCasting worker error: {e}")
                time.sleep(5.0)


TWITCASTING_MANAGER = TwitCastingChatManager()

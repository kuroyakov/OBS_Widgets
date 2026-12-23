"""
Twitch Helix API ＆ OAuth 連携モジュール (server/twitch_api.py)
- アクセストークンの有効性・スコープ検証 (validate_twitch_token)
- リフレッシュトークンによる自動更新 (refresh_twitch_token)
- Twitch Helix API 汎用リクエスト (twitch_request)
- カテゴリ検索 (search_twitch_categories)・broadcaster_id 解決・EventSub 一括登録
"""

import json
import re
import threading
import time
import urllib.request
import urllib.error
import urllib.parse

from .config import (
    SSL_CONTEXT,
    REQUIRED_SCOPES,
    OPTIONAL_PINNED_COMMENT_SCOPES,
    load_twitch_config,
    save_twitch_config
)


def validate_twitch_token(config=None, _retry_on_auth_fail=True):
    """現在のアクセストークンの有効性と付与されているスコープを確認"""
    if config is None:
        config = load_twitch_config()
    access_token = config.get("access_token", "").strip().replace("oauth:", "")
    if not access_token:
        return {
            "valid": False,
            "scopes": [],
            "missing_scopes": REQUIRED_SCOPES,
            "missing_optional_scopes": list(OPTIONAL_PINNED_COMMENT_SCOPES),
            "pinned_comment_authorized": False,
        }

    req = urllib.request.Request(
        "https://id.twitch.tv/oauth2/validate",
        headers={"Authorization": f"OAuth {access_token}"},
        method="GET"
    )
    try:
        with urllib.request.urlopen(req, context=SSL_CONTEXT, timeout=6) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            scopes = data.get("scopes") or []
            missing = [s for s in REQUIRED_SCOPES if s not in scopes]
            missing_optional = [s for s in OPTIONAL_PINNED_COMMENT_SCOPES if s not in scopes]
            return {
                "valid": True,
                "client_id": data.get("client_id", ""),
                "login": data.get("login", ""),
                "user_id": data.get("user_id", ""),
                "scopes": scopes,
                "missing_scopes": missing,
                "missing_optional_scopes": missing_optional,
                "pinned_comment_authorized": len(missing_optional) == 0,
                "expires_in": data.get("expires_in", 0)
            }
    except urllib.error.HTTPError as e:
        if e.code == 401 and _retry_on_auth_fail and config.get("refresh_token"):
            if refresh_twitch_token(config):
                return validate_twitch_token(load_twitch_config(), _retry_on_auth_fail=False)
        if e.code != 401:
            return {
                "valid": False,
                "error": f"HTTP {e.code}",
                "error_type": "http_error",
                "status_code": int(e.code),
                "scopes": [],
                "missing_scopes": REQUIRED_SCOPES,
                "missing_optional_scopes": list(OPTIONAL_PINNED_COMMENT_SCOPES),
                "pinned_comment_authorized": False,
            }
        return {
            "valid": False,
            "error_type": "auth_error",
            "status_code": 401,
            "scopes": [],
            "missing_scopes": REQUIRED_SCOPES,
            "missing_optional_scopes": list(OPTIONAL_PINNED_COMMENT_SCOPES),
            "pinned_comment_authorized": False,
        }
    except Exception as e:
        return {
            "valid": False,
            "error": str(e) or type(e).__name__,
            "error_type": "network_error",
            "scopes": [],
            "missing_scopes": REQUIRED_SCOPES,
            "missing_optional_scopes": list(OPTIONAL_PINNED_COMMENT_SCOPES),
            "pinned_comment_authorized": False,
        }


def test_twitch_connection(config=None, validate_fn=None):
    """Twitch 連携の段階状態と API 疎通結果を T6 分類付きで返す（秘密情報は含めない）。"""
    cfg = load_twitch_config() if config is None else config
    client_id = str(cfg.get("client_id") or "").strip()
    has_client_secret = bool(str(cfg.get("client_secret") or "").strip())
    access_token = str(cfg.get("access_token") or "").strip().replace("oauth:", "")

    stages = {
        "credentials_configured": bool(client_id),
        "has_client_secret": has_client_secret,
        "oauth_authorized": bool(access_token),
        "api_ok": False,
    }

    if not client_id:
        return {
            "status": "ok",
            "platform": "twitch",
            "ok": False,
            "stages": stages,
            "error_category": "unconfigured",
            "error_label": "未設定",
            "transient": False,
            "message": "Twitch の Client ID が未設定です。手順に沿って Client ID を入力・保存してください。",
            "login": "",
            "missing_scopes": list(REQUIRED_SCOPES),
        }

    if not access_token:
        return {
            "status": "ok",
            "platform": "twitch",
            "ok": False,
            "stages": stages,
            "error_category": "unauthorized",
            "error_label": "未認可",
            "transient": False,
            "message": "Twitch の OAuth 認可が未完了です。「Twitch 認可を開始」ボタンから認可してください。",
            "login": "",
            "missing_scopes": list(REQUIRED_SCOPES),
        }

    validator = validate_twitch_token if validate_fn is None else validate_fn
    token_info = validator(cfg)

    if token_info.get("valid"):
        login = str(token_info.get("login") or "").strip()
        missing = list(token_info.get("missing_scopes") or [])
        if missing:
            return {
                "status": "ok",
                "platform": "twitch",
                "ok": False,
                "stages": stages,
                "error_category": "insufficient_scope",
                "error_label": "スコープ不足",
                "transient": False,
                "message": f"必要な権限（スコープ）が {len(missing)} 件不足しています。再認可して全スコープを許可してください。",
                "login": login,
                "missing_scopes": missing,
            }
        stages["api_ok"] = True
        who = f"（@{login}）" if login else ""
        return {
            "status": "ok",
            "platform": "twitch",
            "ok": True,
            "stages": stages,
            "error_category": "",
            "error_label": "",
            "transient": False,
            "message": f"API 疎通 OK{who}",
            "login": login,
            "missing_scopes": [],
        }

    err_type = str(token_info.get("error_type") or "")
    status_code = token_info.get("status_code")
    if err_type == "network_error":
        return {
            "status": "ok",
            "platform": "twitch",
            "ok": False,
            "stages": stages,
            "error_category": "network_error",
            "error_label": "ネットワークエラー",
            "transient": True,
            "message": "Twitch API に接続できませんでした。ネットワーク接続を確認し、時間をおいて再試行してください（設定は保持されています）。",
            "login": "",
            "missing_scopes": list(REQUIRED_SCOPES),
        }
    if err_type == "http_error" and isinstance(status_code, int) and (status_code == 429 or status_code >= 500):
        return {
            "status": "ok",
            "platform": "twitch",
            "ok": False,
            "stages": stages,
            "error_category": "network_error",
            "error_label": "一時的なAPI障害",
            "transient": True,
            "message": f"Twitch 側で一時的なエラーが発生しています (HTTP {status_code})。時間をおいて再試行してください。",
            "login": "",
            "missing_scopes": list(REQUIRED_SCOPES),
        }
    if err_type == "auth_error" or status_code == 401 or (not err_type and not token_info.get("error")):
        stages["oauth_authorized"] = False
        return {
            "status": "ok",
            "platform": "twitch",
            "ok": False,
            "stages": stages,
            "error_category": "auth_error",
            "error_label": "認可エラー",
            "transient": False,
            "message": "アクセストークンが無効または期限切れです。「Twitch 認可を開始」から再認可してください。",
            "login": "",
            "missing_scopes": list(REQUIRED_SCOPES),
        }

    return {
        "status": "ok",
        "platform": "twitch",
        "ok": False,
        "stages": stages,
        "error_category": "api_error",
        "error_label": "APIエラー",
        "transient": False,
        "message": f"Twitch API 検証でエラーが発生しました ({token_info.get('error') or 'unknown'})。",
        "login": "",
        "missing_scopes": list(REQUIRED_SCOPES),
    }


def refresh_twitch_token(config=None):
    """リフレッシュトークンを使って新しいアクセストークンを取得"""
    if config is None:
        config = load_twitch_config()

    client_id = config.get("client_id", "").strip()
    client_secret = config.get("client_secret", "").strip()
    refresh_token = config.get("refresh_token", "").strip()

    if not client_id or not refresh_token:
        return False

    url = "https://id.twitch.tv/oauth2/token"
    params = {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": client_id
    }
    if client_secret:
        params["client_secret"] = client_secret

    data = urllib.parse.urlencode(params).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST")

    try:
        with urllib.request.urlopen(req, context=SSL_CONTEXT, timeout=10) as resp:
            res_json = json.loads(resp.read().decode("utf-8"))
            new_access = res_json.get("access_token")
            new_refresh = res_json.get("refresh_token", refresh_token)
            if new_access:
                save_twitch_config({
                    "access_token": new_access,
                    "refresh_token": new_refresh
                })
                if isinstance(config, dict):
                    config["access_token"] = new_access
                    config["refresh_token"] = new_refresh
                print("✓ Twitch Access Token を自動リフレッシュしました！")
                return True
    except Exception as e:
        print(f"Token refresh failed: {e}")
    return False


def twitch_request(endpoint, method="GET", body=None, config=None, retry_on_auth_fail=True):
    """Twitch Helix API を呼び出すヘルパー（SSL証明書回避 ＆ 401自動リフレッシュ）"""
    if config is None:
        config = load_twitch_config()

    client_id = config.get("client_id", "").strip()
    access_token = config.get("access_token", "").strip().replace("oauth:", "")

    if not client_id or not access_token:
        return {"error": "TwitchのClient IDまたはAccess Tokenが未設定です。"}, 400

    url = f"https://api.twitch.tv/helix/{endpoint}"
    headers = {
        "Client-Id": client_id,
        "Authorization": f"Bearer {access_token}"
    }

    data_bytes = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data_bytes = json.dumps(body).encode("utf-8")

    req = urllib.request.Request(url, data=data_bytes, headers=headers, method=method)

    try:
        with urllib.request.urlopen(req, context=SSL_CONTEXT, timeout=8) as response:
            if response.status == 204:
                return {"status": "success"}, 200
            res_body = response.read().decode("utf-8")
            return json.loads(res_body) if res_body else {"status": "success"}, response.status
    except urllib.error.HTTPError as e:
        if e.code == 401 and retry_on_auth_fail and config.get("refresh_token"):
            print("Access Token expired. Trying refresh...")
            if refresh_twitch_token(config):
                return twitch_request(endpoint, method, body, config=None, retry_on_auth_fail=False)

        err_msg = e.read().decode("utf-8") if e.fp else str(e)
        print(f"Twitch API HTTPError ({e.code}): {err_msg}")
        try:
            err_json = json.loads(err_msg)
            return {"error": err_json.get("message", err_msg), "code": e.code}, e.code
        except Exception:
            return {"error": err_msg, "code": e.code}, e.code
    except Exception as e:
        print(f"Twitch API Request Error: {e}")
        return {"error": str(e)}, 500


def get_broadcaster_id_by_login(login_name, config):
    """ユーザー名から Twitch の broadcaster_id を取得"""
    data, code = twitch_request(f"users?login={urllib.parse.quote(login_name)}", "GET", config=config)
    if code == 200 and data.get("data") and len(data["data"]) > 0:
        return data["data"][0]["id"]
    return None


def send_twitch_chat_message(broadcaster_id, sender_id, message, config=None, twitch_req_fn=None):
    """Twitch Helix POST /helix/chat/messages でチャットメッセージを投稿する。

    注意: pin: true は常に 20 分固定（無期限不可）のため使用せず、投稿のみを行う。
    呼び出し元で data[0].is_sent を検証した上で pin_twitch_chat_message() を実行すること。
    """
    b_id = str(broadcaster_id or "").strip()
    s_id = str(sender_id or "").strip()
    if not b_id or not s_id:
        return {"error": "broadcaster_id と sender_id を指定してください。"}, 400
    if not isinstance(message, str) or not message.strip():
        return {"error": "message を指定してください。"}, 400
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in message):
        return {"error": "message に改行や制御文字は使用できません。"}, 400
    cleaned = message.strip()
    if len(cleaned) > 500:
        return {"error": "message は 500 文字以内で指定してください。"}, 400

    req_fn = twitch_req_fn or twitch_request
    payload = {
        "broadcaster_id": b_id,
        "sender_id": s_id,
        "message": cleaned,
    }
    return req_fn("chat/messages", method="POST", body=payload, config=config)


def pin_twitch_chat_message(broadcaster_id, moderator_id, message_id, config=None, twitch_req_fn=None):
    """Twitch Helix PUT /helix/chat/pins で既存メッセージを無期限ピン留めする。

    duration_seconds は省略し、配信終了までピン留めを維持する。
    """
    b_id = str(broadcaster_id or "").strip()
    m_id = str(moderator_id or "").strip()
    msg_id = str(message_id or "").strip()
    if not b_id or not m_id or not msg_id:
        return {"error": "broadcaster_id, moderator_id, message_id を指定してください。"}, 400
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in (b_id + m_id + msg_id)):
        return {"error": "パラメータに制御文字は使用できません。"}, 400

    req_fn = twitch_req_fn or twitch_request
    params = urllib.parse.urlencode({
        "broadcaster_id": b_id,
        "moderator_id": m_id,
        "message_id": msg_id,
    })
    return req_fn(f"chat/pins?{params}", method="PUT", body=None, config=config)


def get_twitch_pinned_message(broadcaster_id, moderator_id, config=None, twitch_req_fn=None):
    """Twitch Helix GET /helix/chat/pins で現在ピン留め中のメッセージを取得する。"""
    b_id = str(broadcaster_id or "").strip()
    m_id = str(moderator_id or "").strip()
    if not b_id or not m_id:
        return {"error": "broadcaster_id と moderator_id を指定してください。"}, 400
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in (b_id + m_id)):
        return {"error": "パラメータに制御文字は使用できません。"}, 400

    req_fn = twitch_req_fn or twitch_request
    params = urllib.parse.urlencode({
        "broadcaster_id": b_id,
        "moderator_id": m_id,
    })
    return req_fn(f"chat/pins?{params}", method="GET", body=None, config=config)


def search_twitch_categories(query, first=20, config=None):
    """Twitch Helix の search/categories でゲーム/カテゴリを検索する。

    401 自動リフレッシュ・SSL_CONTEXT は twitch_request() を経由して利用する。
    返却候補は [{"id": ..., "name": ...}] のみとし、box_art_url は含めない。
    """
    if not isinstance(query, str):
        return {"error": "検索キーワードは文字列で指定してください。"}, 400
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in query):
        return {"error": "検索キーワードが不正です。"}, 400
    q = query.strip()
    if not q:
        return {"error": "検索キーワードを指定してください。"}, 400
    if len(q) > 100:
        return {"error": "検索キーワードが不正です。"}, 400
    if isinstance(first, bool) or not isinstance(first, int) or first < 1 or first > 50:
        return {"error": "first は 1〜50 の整数で指定してください。"}, 400

    params = urllib.parse.urlencode({"query": q, "first": first})
    res_data, code = twitch_request(f"search/categories?{params}", "GET", config=config)

    if code == 200:
        if not isinstance(res_data, dict) or not isinstance(res_data.get("data"), list):
            return {"error": "Twitch API の応答形式が不正です。"}, 502
        categories = []
        for item in res_data["data"]:
            if not isinstance(item, dict):
                continue
            cat_id = str(item.get("id") or "").strip()
            cat_name = str(item.get("name") or "").strip()
            if cat_id and cat_name:
                categories.append({"id": cat_id, "name": cat_name})
        return {"status": "ok", "categories": categories}, 200

    err_msg = res_data.get("error") if isinstance(res_data, dict) else None
    if code == 400:
        return {"error": err_msg or "リクエストが不正です。"}, 400
    if code == 401:
        return {"error": err_msg or "Access Token が無効または期限切れです。"}, 401
    if code == 429:
        return {"error": err_msg or "Twitch API のレート制限に達しました。"}, 429
    if code >= 500 or code < 200:
        return {"error": err_msg or "Twitch API への接続に失敗しました。"}, 502
    return {"error": err_msg or "Twitch API エラーが発生しました。"}, code


def register_eventsub_subscriptions(session_id, b_id, user_id, config):
    """EventSub WebSocket 用の各種サブスクリプションを一括登録"""
    subscriptions_to_create = [
        {
            "name": "チャットメッセージ",
            "type": "channel.chat.message",
            "version": "1",
            "condition": {"broadcaster_user_id": str(b_id), "user_id": str(user_id)}
        },
        {
            "name": "新規フォロー",
            "type": "channel.follow",
            "version": "2",
            "condition": {"broadcaster_user_id": str(b_id), "moderator_user_id": str(user_id)}
        },
        {
            "name": "チャンネルポイント交換",
            "type": "channel.channel_points_custom_reward_redemption.add",
            "version": "1",
            "condition": {"broadcaster_user_id": str(b_id)}
        },
        {
            "name": "新規サブスク",
            "type": "channel.subscribe",
            "version": "1",
            "condition": {"broadcaster_user_id": str(b_id)}
        },
        {
            "name": "再サブスクメッセージ",
            "type": "channel.subscription.message",
            "version": "1",
            "condition": {"broadcaster_user_id": str(b_id)}
        },
        {
            "name": "サブスクギフト",
            "type": "channel.subscription.gift",
            "version": "1",
            "condition": {"broadcaster_user_id": str(b_id)}
        },
        {
            "name": "ビッツ (Cheer)",
            "type": "channel.cheer",
            "version": "1",
            "condition": {"broadcaster_user_id": str(b_id)}
        },
        {
            "name": "レイド (Raid)",
            "type": "channel.raid",
            "version": "1",
            "condition": {"to_broadcaster_user_id": str(b_id)}
        },
        {
            "name": "ハイプトレイン開始 (UC-09 履歴記録用)",
            "type": "channel.hype_train.begin",
            "version": "2",
            "condition": {"broadcaster_user_id": str(b_id)}
        },
        {
            "name": "ハイプトレイン進行 (UC-09 履歴記録用)",
            "type": "channel.hype_train.progress",
            "version": "2",
            "condition": {"broadcaster_user_id": str(b_id)}
        },
        {
            "name": "ハイプトレイン終了 (UC-09 履歴記録用)",
            "type": "channel.hype_train.end",
            "version": "2",
            "condition": {"broadcaster_user_id": str(b_id)}
        },
        {
            "name": "配信開始 (UC-09 履歴記録用)",
            "type": "stream.online",
            "version": "1",
            "condition": {"broadcaster_user_id": str(b_id)}
        },
        {
            "name": "配信終了 (UC-09 履歴記録用)",
            "type": "stream.offline",
            "version": "1",
            "condition": {"broadcaster_user_id": str(b_id)}
        }
    ]

    results = []
    for sub in subscriptions_to_create:
        payload = {
            "type": sub["type"],
            "version": sub["version"],
            "condition": sub["condition"],
            "transport": {
                "method": "websocket",
                "session_id": session_id
            }
        }
        res_data, code = twitch_request("eventsub/subscriptions", method="POST", body=payload, config=config)
        results.append({
            "name": sub["name"],
            "type": sub["type"],
            "success": code in (200, 202),
            "code": code,
            "error": res_data.get("error") if code not in (200, 202) else None
        })
    return results


_TWITCH_LOGIN_RE = re.compile(r"^[a-z0-9_]{1,25}$")
_AVATAR_POSITIVE_TTL_SEC = 6 * 3600
_AVATAR_NEGATIVE_TTL_SEC = 10 * 60
_AVATAR_CACHE_MAX_ENTRIES = 1000

_avatar_cache_lock = threading.Lock()
_avatar_cache = {}
_avatar_inflight = {}


def clear_twitch_avatar_cache():
    """テスト・再設定用: Twitch アバターインメモリキャッシュを初期化する。"""
    with _avatar_cache_lock:
        _avatar_cache.clear()
        _avatar_inflight.clear()


def normalize_twitch_login(raw_login):
    """Twitch ログイン名を正規化・検証する。不正時は (None, error_message) を返す。"""
    if not isinstance(raw_login, str):
        return None, "login は文字列で指定してください。"
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw_login):
        return None, "login に制御文字は指定できません。"
    login = raw_login.strip().lower()
    if not login or not _TWITCH_LOGIN_RE.match(login):
        return None, "login は英数字・アンダースコア (1〜25文字) で指定してください。"
    return login, None


def _store_avatar_cache_locked(login, *, avatar_url, found, expires_at):
    if login in _avatar_cache:
        del _avatar_cache[login]
    while len(_avatar_cache) >= _AVATAR_CACHE_MAX_ENTRIES:
        oldest_key = next(iter(_avatar_cache))
        del _avatar_cache[oldest_key]
    _avatar_cache[login] = {
        "avatar_url": avatar_url,
        "found": found,
        "expires_at": expires_at,
    }


def resolve_twitch_user_avatar(raw_login, config=None, clock=time.monotonic):
    """Twitch Helix users API からユーザーのアバター画像 URL を解決する。

    - 成功 (ユーザー存在): ({"status": "ok", ..., "found": True}, 200) を 6 時間キャッシュ
    - 未存在 (data: []): ({"status": "ok", ..., "found": False}, 200) を 10 分ネガティブキャッシュ
    - 一時エラー (未設定/401/429/5xx/タイムアウト): degraded 200 を返しキャッシュしない
    """
    login, err_msg = normalize_twitch_login(raw_login)
    if login is None:
        return {"error": err_msg}, 400

    with _avatar_cache_lock:
        now = clock()
        entry = _avatar_cache.get(login)
        if entry is not None:
            if now < entry["expires_at"]:
                return {
                    "status": "ok",
                    "login": login,
                    "avatar_url": entry["avatar_url"],
                    "found": entry["found"],
                    "cached": True,
                }, 200
            del _avatar_cache[login]

        inflight = _avatar_inflight.get(login)
        if inflight is None:
            ev = threading.Event()
            holder = {}
            _avatar_inflight[login] = (ev, holder)
            is_leader = True
        else:
            ev, holder = inflight
            is_leader = False

    if not is_leader:
        ev.wait(timeout=10.0)
        shared = holder.get("res")
        if shared is not None:
            body, code = shared
            return dict(body), code
        return {
            "status": "degraded",
            "login": login,
            "avatar_url": None,
            "found": None,
            "cached": False,
            "reason": "twitch_unavailable",
        }, 200

    try:
        try:
            data, code = twitch_request(
                f"users?login={urllib.parse.quote(login)}",
                "GET",
                config=config,
            )
        except Exception:
            data, code = {"error": "twitch_request_failed"}, 500

        if code == 200 and isinstance(data, dict) and isinstance(data.get("data"), list):
            users = data["data"]
            if len(users) > 0 and isinstance(users[0], dict):
                raw_url = users[0].get("profile_image_url")
                avatar_url = (
                    raw_url.strip()
                    if isinstance(raw_url, str) and raw_url.strip().startswith("https://")
                    else None
                )
                with _avatar_cache_lock:
                    _store_avatar_cache_locked(
                        login,
                        avatar_url=avatar_url,
                        found=True,
                        expires_at=clock() + _AVATAR_POSITIVE_TTL_SEC,
                    )
                result = (
                    {
                        "status": "ok",
                        "login": login,
                        "avatar_url": avatar_url,
                        "found": True,
                        "cached": False,
                    },
                    200,
                )
            else:
                with _avatar_cache_lock:
                    _store_avatar_cache_locked(
                        login,
                        avatar_url=None,
                        found=False,
                        expires_at=clock() + _AVATAR_NEGATIVE_TTL_SEC,
                    )
                result = (
                    {
                        "status": "ok",
                        "login": login,
                        "avatar_url": None,
                        "found": False,
                        "cached": False,
                    },
                    200,
                )
        else:
            result = (
                {
                    "status": "degraded",
                    "login": login,
                    "avatar_url": None,
                    "found": None,
                    "cached": False,
                    "reason": "twitch_unavailable",
                },
                200,
            )

        holder["res"] = result
        return dict(result[0]), result[1]
    finally:
        with _avatar_cache_lock:
            current = _avatar_inflight.get(login)
            if current is not None and current[0] is ev:
                del _avatar_inflight[login]
        ev.set()

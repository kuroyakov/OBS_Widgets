"""
設定管理・定数モジュール (server/config.py)
- サーバーポート・ベースディレクトリ・SSLコンテキスト管理
- Twitch OAuth スコープ定義・カテゴリプリセット定義
- twitch_config.json のスレッドセーフな読み込み・アトミック保存・空文字上書き保護
"""

import os
import re
import ssl
import sys
import copy
import json
import secrets
import threading
import time

DEFAULT_PORT = 8080
DEFAULT_TLS_PORT = 8443
ENV_PORT = "OBS_WIDGETS_PORT"
ENV_TLS_PORT = "OBS_WIDGETS_TLS_PORT"

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# TLS (Issue #94 フェーズ1)。証明書と秘密鍵の両方が certs/ に置かれた場合のみ、
# server.py が HTTPS リスナー (TLS_PORT) を追加で起動する。無い場合は従来通り
# HTTP のみで動作する。certs/ は .gitignore 対象 (秘密鍵をコミットしない)。
TLS_CERT_FILE = os.path.join(BASE_DIR, "certs", "tls-cert.pem")
TLS_KEY_FILE = os.path.join(BASE_DIR, "certs", "tls-key.pem")


def is_tls_configured(cert_file=TLS_CERT_FILE, key_file=TLS_KEY_FILE):
    """証明書と秘密鍵の両方が存在し、TLS リスナーが有効になる構成かを返す。"""
    return os.path.isfile(cert_file) and os.path.isfile(key_file)


def resolve_port(env_name, default, environ=None):
    """環境変数から待受ポートを解決・検証する (Issue #45)。

    未設定または空白のみの場合は default を返す。
    設定されている場合は 1〜65535 の整数のみ許可し、不正値は ValueError を送出する。
    """
    env = os.environ if environ is None else environ
    raw_value = env.get(env_name)
    if raw_value is None:
        return default
    raw = str(raw_value).strip()
    if not raw:
        return default
    if not (raw.isascii() and raw.isdigit()):
        raise ValueError(f"{env_name} は 1〜65535 の整数で指定してください: {raw_value!r}")
    port = int(raw)
    if port < 1 or port > 65535:
        raise ValueError(f"{env_name} は 1〜65535 の範囲で指定してください: {port}")
    return port


def resolve_ports(environ=None, tls_enabled=None):
    """HTTP / TLS の待受ポートを解決し、TLS 有効時は重複がないことを検証して返す。"""
    port = resolve_port(ENV_PORT, DEFAULT_PORT, environ=environ)
    tls_port = resolve_port(ENV_TLS_PORT, DEFAULT_TLS_PORT, environ=environ)
    if tls_enabled is None:
        tls_enabled = is_tls_configured()
    if tls_enabled and port == tls_port:
        raise ValueError(f"{ENV_PORT} と {ENV_TLS_PORT} に同じポート ({port}) は指定できません")
    return port, tls_port


PORT, TLS_PORT = resolve_ports()

# OBS WebSocket トンネル (Issue #115)。HTTPS で開いたページからは平文 ws:// へ
# 接続できない (混合コンテンツ) ため、TLS リスナーにだけ WebSocket トンネルの
# パスを用意し、サーバーが OBS WebSocket (ループバック) へバイト列を中継する。
OBS_WS_TUNNEL_PATH = "/obs-ws"
OBS_WS_UPSTREAM_HOST = "127.0.0.1"
OBS_WS_UPSTREAM_PORT = 4455
CONFIG_FILE = os.path.join(BASE_DIR, "twitch_config.json")

_CONFIG_LOCK = threading.RLock()

# 空文字や空白のみで既存の設定値を誤って消去しないように保護する重要キー
_PROTECTED_NON_EMPTY_KEYS = (
    "client_id",
    "client_secret",
    "access_token",
    "refresh_token",
    "obs_password",
    "broadcaster_id",
    "channel_name",
    "api_token",
    "twitcasting_client_id",
    "twitcasting_client_secret",
    "twitcasting_access_token",
)

# OS 別の既知 CA バンドル候補 (Issue #58: certifi 不在の素の Python 向けフォールバック)
_OS_CA_BUNDLE_CANDIDATES = {
    "darwin": (
        "/etc/ssl/cert.pem",
        "/opt/homebrew/etc/ca-certificates/cert.pem",
        "/usr/local/etc/ca-certificates/cert.pem",
    ),
    "linux": (
        "/etc/ssl/certs/ca-certificates.crt",
        "/etc/pki/tls/certs/ca-bundle.crt",
        "/etc/ssl/cert.pem",
    ),
}


def _try_load_ca_file(ctx, path):
    """CA バンドルファイルを読み込み、エラー時は例外を出さずエラー文字列を返す。"""
    if not path:
        return "empty CA bundle path"
    try:
        if not os.path.isfile(path):
            return f"CA bundle not found: {path}"
        if os.path.getsize(path) <= 0:
            return f"CA bundle is empty: {path}"
        ctx.load_verify_locations(cafile=path)
        return None
    except Exception as e:
        return f"{path}: {e}"


def build_outbound_ssl_context(platform=None, candidates=None, certifi_module=None):
    """サーバー発 HTTPS 用の SSLContext と CA ストア確保メタデータを構築する (Issue #58)。

    解決順: 既定ストア (SSL_CERT_FILE / システムストア) → certifi → OS 候補パス。
    証明書検証は常時有効 (CERT_REQUIRED / check_hostname=True) とし、
    検証を無効化するフォールバックは絶対に置かない (S-07)。
    """
    target_platform = sys.platform if platform is None else platform
    last_error = None
    source = "none"

    ctx = ssl.create_default_context()
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.check_hostname = True

    if len(ctx.get_ca_certs()) > 0:
        source = "system_default"
    else:
        # 2. certifi フォールバック
        try:
            mod = certifi_module
            if mod is None:
                import certifi as mod  # type: ignore
            where_fn = getattr(mod, "where", None)
            certifi_path = where_fn() if callable(where_fn) else None
            err = _try_load_ca_file(ctx, certifi_path)
            if err is not None:
                last_error = err
            elif len(ctx.get_ca_certs()) > 0:
                source = "certifi"
        except Exception as e:
            last_error = f"certifi unavailable: {e}"

    # 3. OS 候補パスフォールバック
    if len(ctx.get_ca_certs()) == 0:
        os_candidates = (
            _OS_CA_BUNDLE_CANDIDATES.get(target_platform, ())
            if candidates is None
            else candidates
        )
        for path in os_candidates:
            err = _try_load_ca_file(ctx, path)
            if err is not None:
                last_error = err
                continue
            if len(ctx.get_ca_certs()) > 0:
                source = f"os_bundle:{path}"
                last_error = None
                break
            last_error = f"no CA certificates loaded from {path}"

    ca_count = len(ctx.get_ca_certs())
    ok = ca_count > 0
    if ok:
        last_error = None
    elif not last_error:
        last_error = "no CA certificates available in SSL context"

    info = {
        "ok": ok,
        "ca_count": ca_count,
        "source": source,
        "error": last_error,
    }
    return ctx, info


SSL_CONTEXT, SSL_CONTEXT_INFO = build_outbound_ssl_context()


# 必要な Twitch OAuth スコープ一覧（カテゴリ・タイトル変更 ＋ チャット ＋ フォロー ＋ チャネポ ＋ サブスク ＋ ビッツ）
REQUIRED_SCOPES = [
    "channel:manage:broadcast",
    "user:read:chat",
    "chat:read",
    "moderator:read:followers",
    "channel:read:redemptions",
    "channel:read:subscriptions",
    "channel:read:hype_train",
    "bits:read"
]

# カテゴリプリセット定義
# プリセット自体は公開側の Widget では使用しない個々の利用者向け設定のため、
# コードには組み込まず、twitch_config.json の category_presets で定義します
# （サーバー起動時に _apply_category_preset_overrides が読み込みます）。
# 形式: {"キー": {"game_id": "...", "game_name": "...", "display_name": "...",
#                "default_title": "..."}}
CATEGORY_PRESETS = {}

DEFAULT_COMMENT_VIEWER_SETTINGS = {
    "tts_enabled": True,
    "voicevox_url": "http://127.0.0.1:50021",
    "speaker_id": 3,          # 3: ずんだもん（ノーマル）
    "tts_speed": 1.05,
    "tts_volume": 1.0,
    "read_username": False,
    "read_alerts": True,
    "translate_enabled": True,
    "max_comments": 8,
    "hide_after_sec": 0       # 0 = 消さない（常時表示）、正数の場合は秒数後にフェードアウト
}


# load_twitch_config のキャッシュ (Issue #106 / 監査 P-02)。
# ファイルの stat (パス, mtime_ns, サイズ, inode, mode, ctime_ns) が変わらなければ読み直さない。
# chmod による権限修復でも自動回復できるよう st_mode / st_ctime_ns も含める (Issue #148)。
# save_twitch_config は os.replace でファイルを差し替えるため stat が変わり、
# 次回の読み込みで自動的に再読込される。
# 返り値は呼び出し側が書き換える前提（save の current.update() 等）のため、
# キャッシュ本体は返さず毎回ディープコピーを返す。
CONFIG_STATUS_OK = "ok"
CONFIG_STATUS_MISSING = "missing"
CONFIG_STATUS_CORRUPT = "corrupt"

CONFIG_ERROR_INVALID_JSON = "invalid_json"
CONFIG_ERROR_INVALID_ENCODING = "invalid_encoding"
CONFIG_ERROR_ROOT_NOT_OBJECT = "root_not_object"
CONFIG_ERROR_READ_ERROR = "read_error"


class ConfigCorruptError(RuntimeError):
    """twitch_config.json が破損しているため保存を抑止した際に送出される例外 (Issue #148)。"""


_CONFIG_CACHE = {"key": None, "value": None, "status": None}


def _make_config_status(status, error_code=None, line=None, column=None):
    """設定ファイル読込状態の構造化辞書を生成する (Issue #148)。

    設定値・ファイル本文・フルパス・例外生文字列を一切含めない。
    line / column は正の整数のみ許可する。
    """
    safe_line = line if isinstance(line, int) and not isinstance(line, bool) and line > 0 else None
    safe_column = column if isinstance(column, int) and not isinstance(column, bool) and column > 0 else None
    return {
        "status": status,
        "error_code": error_code,
        "line": safe_line,
        "column": safe_column,
    }


def _config_file_key():
    try:
        st = os.stat(CONFIG_FILE)
        return (CONFIG_FILE, st.st_mtime_ns, st.st_size, st.st_ino, st.st_mode, st.st_ctime_ns)
    except OSError:
        return (CONFIG_FILE, None, None, None, None, None)


def _ensure_config_loaded_locked():
    """_CONFIG_LOCK 保持下で最新の設定と読込状態をキャッシュへ反映する。"""
    key = _config_file_key()
    cached = _CONFIG_CACHE["value"]
    cached_status = _CONFIG_CACHE.get("status")
    if cached is not None and cached_status is not None and _CONFIG_CACHE["key"] == key:
        return
    fresh, status = _load_twitch_config_uncached_with_status()
    _CONFIG_CACHE["key"] = key
    _CONFIG_CACHE["value"] = fresh
    _CONFIG_CACHE["status"] = status


def load_twitch_config():
    with _CONFIG_LOCK:
        _ensure_config_loaded_locked()
        return copy.deepcopy(_CONFIG_CACHE["value"])


def get_twitch_config_status():
    """twitch_config.json の読込状態を構造化辞書で返す（防御コピー、自動回復対応）。"""
    with _CONFIG_LOCK:
        _ensure_config_loaded_locked()
        return copy.deepcopy(_CONFIG_CACHE["status"])


def _apply_category_preset_overrides():
    """twitch_config.json の category_presets を CATEGORY_PRESETS へ読み込む。

    例: {"category_presets": {"chat": {"game_id": "509658", "game_name": "Just Chatting",
    "display_name": "雑談", "default_title": "自分の配信タイトル"}}}
    サーバー起動時に一度だけ適用されます。
    """
    try:
        overrides = load_twitch_config().get("category_presets")
    except Exception:
        return
    if not isinstance(overrides, dict):
        return
    for key, vals in overrides.items():
        if isinstance(vals, dict):
            CATEGORY_PRESETS.setdefault(key, {}).update(vals)




def _scrub_template_placeholders(cfg):
    """テンプレート (twitch_config.example.json) のプレースホルダ値を未設定として扱う (Issue #176)。

    テンプレートをコピーしただけの状態で残る "YOUR_..." は実値ではない。
    特に broadcaster_id が残ると、トークン保存時のチャンネル一致チェック
    (Issue #99) が「設定済みチャンネルと不一致」と判定し、初回 OAuth が
    403 で拒否される。読み込み時に空文字へ寄せ、未設定として扱う。
    broadcaster_id は Twitch のユーザー ID (数字のみ) でない値も未設定として扱う。
    """
    for key in _PROTECTED_NON_EMPTY_KEYS:
        value = cfg.get(key)
        if isinstance(value, str) and value.startswith("YOUR_"):
            cfg[key] = ""
    bid = cfg.get("broadcaster_id")
    if isinstance(bid, str) and bid and not (bid.isascii() and bid.isdigit()):
        cfg["broadcaster_id"] = ""


def _backup_corrupt_config_file():
    """読み込みに失敗した twitch_config.json を退避する (Issue #185 [6-2])。

    破損した状態で設定保存が走ると、デフォルト値に差分をマージした内容で
    ファイルが上書きされ、client_secret やトークンが失われる。元ファイルを
    `.corrupt` へ退避し、手動復旧の余地を残す。既存の退避と内容が異なる
    破損の場合は、時刻付きの名前で別に残す。
    """
    try:
        with open(CONFIG_FILE, "rb") as f:
            corrupt = f.read()
    except OSError:
        return
    if not corrupt:
        return
    backup = CONFIG_FILE + ".corrupt"
    try:
        if os.path.exists(backup):
            with open(backup, "rb") as f:
                if f.read() == corrupt:
                    return
            backup = CONFIG_FILE + ".corrupt-" + time.strftime("%Y%m%d%H%M%S")
        with open(backup, "wb") as f:
            f.write(corrupt)
        print(f"twitch_config.json を読み込めなかったため退避しました: {os.path.basename(backup)}")
    except OSError as e:
        print(f"Error backing up corrupt twitch_config.json: {type(e).__name__}")


def _load_twitch_config_uncached_with_status():
    with _CONFIG_LOCK:
        base = {
            "client_id": "",
            "client_secret": "",
            "access_token": "",
            "obs_password": "",
            "api_token": "",
            "current_ticker": "",
            "ticker_speed": 80,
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
            "viewer_settings": DEFAULT_COMMENT_VIEWER_SETTINGS.copy()
        }
        if not os.path.exists(CONFIG_FILE):
            return base, _make_config_status(CONFIG_STATUS_MISSING)
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                base.update(loaded)
                if "viewer_settings" in loaded and isinstance(loaded["viewer_settings"], dict):
                    merged_vs = DEFAULT_COMMENT_VIEWER_SETTINGS.copy()
                    merged_vs.update(loaded["viewer_settings"])
                    base["viewer_settings"] = merged_vs
                _scrub_template_placeholders(base)
                return base, _make_config_status(CONFIG_STATUS_OK)
            print("Error loading twitch_config.json: root_not_object (root must be a JSON object)")
            _backup_corrupt_config_file()
            return base, _make_config_status(CONFIG_STATUS_CORRUPT, CONFIG_ERROR_ROOT_NOT_OBJECT)
        except FileNotFoundError:
            return base, _make_config_status(CONFIG_STATUS_MISSING)
        except UnicodeDecodeError:
            print("Error loading twitch_config.json: invalid_encoding")
            _backup_corrupt_config_file()
            return base, _make_config_status(CONFIG_STATUS_CORRUPT, CONFIG_ERROR_INVALID_ENCODING)
        except json.JSONDecodeError as e:
            status = _make_config_status(
                CONFIG_STATUS_CORRUPT,
                CONFIG_ERROR_INVALID_JSON,
                line=e.lineno,
                column=e.colno,
            )
            print(
                f"Error loading twitch_config.json: invalid_json"
                f" (line {status['line']}, column {status['column']})"
            )
            _backup_corrupt_config_file()
            return base, status
        except Exception:
            print("Error loading twitch_config.json: read_error")
            _backup_corrupt_config_file()
            return base, _make_config_status(CONFIG_STATUS_CORRUPT, CONFIG_ERROR_READ_ERROR)


def _load_twitch_config_uncached():
    cfg, _ = _load_twitch_config_uncached_with_status()
    return cfg


# HTTP API (/api/twitch/save-config) からクライアントが保存できる設定キーのホワイトリスト (Issue #49)。
# obs_ws_host / obs_ws_port / api_token 等は HTTP API 経由で変更させない。
CLIENT_WRITABLE_CONFIG_KEYS = frozenset({
    "client_id",
    "client_secret",
    "access_token",
    "refresh_token",
    "broadcaster_id",
    "channel_name",
    "obs_password",
    "current_ticker",
    "ticker_speed",
    "ticker_presets",
    "title_templates",
    "category_presets",
    "x_share_prefix",
    "youtube_handle",
    "youtube_video_id",
    "twitcasting_user_id",
    "pngtuber_source_name",
    "viewer_settings",
})


def save_twitch_config(data, allow_empty_keys=(), allow_api_token=False, allowed_keys=None):
    if not isinstance(data, dict):
        return load_twitch_config()

    allowed_set = frozenset(allowed_keys) if allowed_keys is not None else None

    with _CONFIG_LOCK:
        _ensure_config_loaded_locked()
        if _CONFIG_CACHE["status"].get("status") == CONFIG_STATUS_CORRUPT:
            raise ConfigCorruptError("twitch_config.json is corrupt; save aborted")
        current = copy.deepcopy(_CONFIG_CACHE["value"])
        sanitized = {}

        for k, v in data.items():
            # api_token はサーバー生成専用 (get_or_create_api_token) で、外部からの
            # 保存データに含まれていても書き込まない (Issue #174、多層防御)
            if k == "api_token" and not allow_api_token:
                continue
            if allowed_set is not None and k not in allowed_set:
                continue
            if k in _PROTECTED_NON_EMPTY_KEYS and k not in allow_empty_keys:
                if v is None or (isinstance(v, str) and v.strip() == ""):
                    if current.get(k):
                        continue
            sanitized[k] = v

        if "viewer_settings" in sanitized and isinstance(sanitized["viewer_settings"], dict):
            vs = current.get("viewer_settings", DEFAULT_COMMENT_VIEWER_SETTINGS.copy()).copy()
            vs.update(sanitized["viewer_settings"])
            sanitized["viewer_settings"] = vs

        current.update(sanitized)

        tmp_file = f"{CONFIG_FILE}.tmp.{threading.get_ident()}"
        try:
            with open(tmp_file, "w", encoding="utf-8") as f:
                json.dump(current, f, indent=2, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            if os.name == "posix":
                os.chmod(tmp_file, 0o600)
            os.replace(tmp_file, CONFIG_FILE)
            _CONFIG_CACHE["key"] = None
        except Exception as e:
            print(f"Error saving twitch_config.json: {type(e).__name__}")
            try:
                if os.path.exists(tmp_file):
                    os.remove(tmp_file)
            except Exception:
                pass
        return current


def get_or_create_api_token():
    """状態変更 API 用の共有トークンを返す。未設定なら生成して保存する (Issue #46)。

    トークンは Git 管理外の twitch_config.json にのみ保持し、HTTP では
    localhost 限定の発行エンドポイント以外で返さない。
    設定ファイル破損時は破損ファイルを自動上書きしない (Issue #148)。
    """
    with _CONFIG_LOCK:
        token = load_twitch_config().get("api_token", "")
        if token:
            return token
        if get_twitch_config_status().get("status") == CONFIG_STATUS_CORRUPT:
            return ""
        token = secrets.token_urlsafe(24)
        save_twitch_config({"api_token": token}, allow_api_token=True)
        return token


ENV_LOCAL_JS_FILE = os.path.join(BASE_DIR, "shared", "env-config.local.js")
_ENV_LOCAL_PW_RE = re.compile(r"OBS_DEFAULT_PASSWORD\s*:\s*(['\"])((?:\\.|(?!\1).)*)\1")
_ENV_LOCAL_CACHE = {"key": None, "password": ""}

_OBS_NAME_KEY_MAP = {
    "OBS_SCENE_NAMES": "obs_scene_names",
    "OBS_MEDIA_SOURCES": "obs_media_sources",
    "OBS_FILTER_NAMES": "obs_filter_names",
    "OBS_AUDIO_SOURCES": "obs_audio_sources",
}
_ENV_LOCAL_NAMES_CACHE = {"key": None, "value": None}


def _empty_obs_names():
    return {
        "obs_scene_names": {},
        "obs_media_sources": {},
        "obs_filter_names": {},
        "obs_audio_sources": {},
        "pngtuber_source_name": "",
    }


def _decode_js_string(text, start_idx):
    """JS 文字列リテラル (start_idx は開始クォート位置) を安全にデコードし (文字列, 次のインデックス) を返す。"""
    quote = text[start_idx]
    n = len(text)
    i = start_idx + 1
    out = []
    simple_escapes = {
        "'": "'",
        '"': '"',
        "\\": "\\",
        "n": "\n",
        "r": "\r",
        "t": "\t",
        "b": "\b",
        "f": "\f",
        "v": "\v",
    }
    while i < n:
        ch = text[i]
        if ch == quote:
            return "".join(out), i + 1
        if ch == "\\":
            i += 1
            if i >= n:
                break
            esc = text[i]
            if esc in simple_escapes:
                out.append(simple_escapes[esc])
                i += 1
            elif esc == "\r":
                i += 2 if (i + 1 < n and text[i + 1] == "\n") else 1
            elif esc == "\n":
                i += 1
            elif esc == "0" and (i + 1 >= n or not text[i + 1].isdigit()):
                out.append("\0")
                i += 1
            elif esc == "x" and i + 2 < n:
                hex_part = text[i + 1 : i + 3]
                if all(c in "0123456789abcdefABCDEF" for c in hex_part):
                    out.append(chr(int(hex_part, 16)))
                    i += 3
                else:
                    out.append(esc)
                    i += 1
            elif esc == "u":
                if i + 1 < n and text[i + 1] == "{":
                    end_brace = text.find("}", i + 2)
                    if end_brace != -1 and end_brace > i + 2:
                        hex_part = text[i + 2 : end_brace]
                        if all(c in "0123456789abcdefABCDEF" for c in hex_part):
                            cp = int(hex_part, 16)
                            if 0 <= cp <= 0x10FFFF:
                                out.append(chr(cp))
                                i = end_brace + 1
                                continue
                if i + 4 < n:
                    hex_part = text[i + 1 : i + 5]
                    if all(c in "0123456789abcdefABCDEF" for c in hex_part):
                        out.append(chr(int(hex_part, 16)))
                        i += 5
                        continue
                out.append(esc)
                i += 1
            else:
                out.append(esc)
                i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out), i


def _tokenize_js_object_literals(text):
    """JS テキストをコメント除去しつつ安全にトークン列へ分解する (eval 不使用)。"""
    tokens = []
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if ch.isspace():
            i += 1
            continue
        if ch == "/" and i + 1 < n:
            nxt = text[i + 1]
            if nxt == "/":
                nl = text.find("\n", i + 2)
                i = n if nl == -1 else nl + 1
                continue
            if nxt == "*":
                end = text.find("*/", i + 2)
                i = n if end == -1 else end + 2
                continue
        if ch in ("'", '"'):
            val, i = _decode_js_string(text, i)
            tokens.append(("STR", val))
            continue
        if ch in "{}:,=;()[]":
            tokens.append(("PUNCT", ch))
            i += 1
            continue
        if ch.isalpha() or ch in ("_", "$"):
            j = i + 1
            while j < n and (text[j].isalnum() or text[j] in ("_", "$")):
                j += 1
            tokens.append(("IDENT", text[i:j]))
            i = j
            continue
        tokens.append(("OTHER", ch))
        i += 1
    return tokens


def _skip_balanced(tokens, idx):
    """idx 位置の '{' または '[' に対応する閉じ括弧の次のインデックスを返す。"""
    open_ch = tokens[idx][1]
    close_ch = "}" if open_ch == "{" else "]"
    depth = 1
    i = idx + 1
    n = len(tokens)
    while i < n and depth > 0:
        if tokens[i] == ("PUNCT", open_ch):
            depth += 1
        elif tokens[i] == ("PUNCT", close_ch):
            depth -= 1
        i += 1
    return i


def _parse_flat_string_dict(tokens, open_brace_idx):
    """'{' トークン位置から対応する '}' までの key: string 辞書を抽出する。"""
    result = {}
    i = open_brace_idx + 1
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        if tok == ("PUNCT", "}"):
            return result, i + 1
        if tok == ("PUNCT", ","):
            i += 1
            continue
        if tok[0] not in ("IDENT", "STR"):
            if tok in (("PUNCT", "{"), ("PUNCT", "[")):
                i = _skip_balanced(tokens, i)
            else:
                i += 1
            continue
        key = tok[1]
        i += 1
        if i >= n or tokens[i] != ("PUNCT", ":"):
            while i < n and tokens[i] not in (("PUNCT", ","), ("PUNCT", "}")):
                if tokens[i] in (("PUNCT", "{"), ("PUNCT", "[")):
                    i = _skip_balanced(tokens, i)
                else:
                    i += 1
            continue
        i += 1
        if i >= n:
            break
        val_tok = tokens[i]
        if val_tok[0] == "STR":
            result[key] = val_tok[1]
            i += 1
        elif val_tok in (("PUNCT", "{"), ("PUNCT", "[")):
            i = _skip_balanced(tokens, i)
        else:
            while i < n and tokens[i] not in (("PUNCT", ","), ("PUNCT", "}")):
                i += 1
        if i < n and tokens[i] == ("PUNCT", ","):
            i += 1
    return result, i


def _parse_obs_names_from_js(text):
    """JS テキストから OBS_SCENE_NAMES 等のオブジェクトリテラルと PNGTUBER_SOURCE_NAME を抽出する。"""
    out = _empty_obs_names()
    tokens = _tokenize_js_object_literals(text)
    i = 0
    n = len(tokens)
    brace_depth = 0
    while i < n:
        tok = tokens[i]
        if tok == ("PUNCT", "{"):
            brace_depth += 1
            i += 1
            continue
        if tok == ("PUNCT", "}"):
            if brace_depth > 0:
                brace_depth -= 1
            i += 1
            continue
        if brace_depth == 1 and tok[0] in ("IDENT", "STR"):
            if tok[1] in _OBS_NAME_KEY_MAP:
                if i + 2 < n and tokens[i + 1] == ("PUNCT", ":") and tokens[i + 2] == ("PUNCT", "{"):
                    field_name = _OBS_NAME_KEY_MAP[tok[1]]
                    parsed_dict, next_i = _parse_flat_string_dict(tokens, i + 2)
                    out[field_name] = parsed_dict
                    i = next_i
                    continue
            elif tok[1] == "PNGTUBER_SOURCE_NAME":
                if i + 2 < n and tokens[i + 1] == ("PUNCT", ":") and tokens[i + 2][0] == "STR":
                    out["pngtuber_source_name"] = tokens[i + 2][1]
                    i += 3
                    continue
        i += 1
    return out


def read_env_local_obs_password(env_file=None, cache=None):
    """shared/env-config.local.js に書かれた OBS_DEFAULT_PASSWORD をフォールバック読み取りする。"""
    path = ENV_LOCAL_JS_FILE if env_file is None else env_file
    cache_dict = _ENV_LOCAL_CACHE if cache is None else cache
    try:
        st = os.stat(path)
        key = (path, st.st_mtime_ns, st.st_size)
    except OSError:
        return ""
    with _CONFIG_LOCK:
        if cache_dict.get("key") == key:
            return cache_dict.get("password", "")
    pw = ""
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
        m = _ENV_LOCAL_PW_RE.search(text)
        if m:
            raw_val = re.sub(r"\\([\\'\"])", r"\1", m.group(2))
            if raw_val and raw_val != "YOUR_OBS_PASSWORD":
                pw = raw_val
    except OSError:
        pw = ""
    with _CONFIG_LOCK:
        cache_dict["key"] = key
        cache_dict["password"] = pw
    return pw


def read_env_local_obs_names(env_file=None, cache=None):
    """shared/env-config.local.js に書かれた OBS 名前設定を安全に読み取る (Issue #25)。"""
    path = ENV_LOCAL_JS_FILE if env_file is None else env_file
    cache_dict = _ENV_LOCAL_NAMES_CACHE if cache is None else cache
    with _CONFIG_LOCK:
        try:
            st = os.stat(path)
            key = (path, st.st_mtime_ns, st.st_size)
        except OSError:
            key = (path, None, None)
        if cache_dict.get("value") is not None and cache_dict.get("key") == key:
            return copy.deepcopy(cache_dict["value"])
        parsed = _empty_obs_names()
        if key[1] is not None:
            try:
                with open(path, "r", encoding="utf-8") as f:
                    text = f.read()
                parsed = _parse_obs_names_from_js(text)
            except OSError:
                parsed = _empty_obs_names()
        cache_dict["key"] = key
        cache_dict["value"] = parsed
        return copy.deepcopy(parsed)


# カテゴリプリセットの上書き適用（load_twitch_config 一式の定義後に実行）
_apply_category_preset_overrides()

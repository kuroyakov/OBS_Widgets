"""
設定管理・定数モジュール (server/config.py)
- サーバーポート・ベースディレクトリ・SSLコンテキスト管理
- Twitch OAuth スコープ定義・カテゴリプリセット定義
- twitch_config.json のスレッドセーフな読み込み・アトミック保存・空文字上書き保護
"""

import os
import ntpath
import posixpath
import re
import ssl
import stat
import sys
import copy
import json
import math
import secrets
import shutil
import tempfile
import threading
import time

try:
    from .version import (
        APP_VERSION,
        PACKAGE_MARKER_FILENAME,
        has_git_marker,
        has_package_marker,
        resolve_install_mode,
    )
except ImportError:
    APP_VERSION = "1.3.1"
    PACKAGE_MARKER_FILENAME = ".obs-widgets-package.json"

    def has_git_marker(base_dir=None):
        root = BASE_DIR if base_dir is None else os.fspath(base_dir)
        return os.path.lexists(os.path.join(root, ".git"))

    def has_package_marker(base_dir=None):
        root = BASE_DIR if base_dir is None else os.fspath(base_dir)
        marker = os.path.join(root, PACKAGE_MARKER_FILENAME)
        try:
            return (not os.path.islink(marker)) and os.path.isfile(marker)
        except OSError:
            return False

    def resolve_install_mode(base_dir=None):
        if has_git_marker(base_dir):
            return "dev"
        if has_package_marker(base_dir):
            return "package"
        return "source"

DEFAULT_PORT = 8080
DEFAULT_TLS_PORT = 8443
ENV_PORT = "OBS_WIDGETS_PORT"
ENV_TLS_PORT = "OBS_WIDGETS_TLS_PORT"
ENV_DATA_DIR = "OBS_WIDGETS_DATA_DIR"
APP_DATA_DIR_NAME = "OBS_Widgets"

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_MIGRATION_LOCK = threading.RLock()


def _expand_tilde_with_env(raw_path, env, *, is_win):
    path_mod = ntpath if is_win else posixpath
    if raw_path == "~" or raw_path.startswith("~/") or (is_win and raw_path.startswith("~\\")):
        home_key = "USERPROFILE" if is_win else "HOME"
        home = str(env.get(home_key) or "").strip()
        if home and path_mod.isabs(home):
            return home if raw_path == "~" else path_mod.join(home, raw_path[2:])
    return os.path.expanduser(raw_path)


def _resolve_os_external_data_dir(root, env, *, target_platform, use_host_home_fallback):
    """配布パッケージ環境向けの OS 標準外部データディレクトリを返す。"""
    if target_platform == "win32":
        appdata = str(env.get("APPDATA") or "").strip()
        if appdata and ntpath.isabs(appdata):
            return ntpath.normpath(ntpath.join(appdata, APP_DATA_DIR_NAME, "data"))
        profile = str(env.get("USERPROFILE") or "").strip()
        if profile and ntpath.isabs(profile):
            return ntpath.normpath(
                ntpath.join(profile, "AppData", "Roaming", APP_DATA_DIR_NAME, "data")
            )
        if use_host_home_fallback and sys.platform == "win32":
            home = os.path.expanduser("~")
            if home and ntpath.isabs(home):
                return ntpath.normpath(
                    ntpath.join(home, "AppData", "Roaming", APP_DATA_DIR_NAME, "data")
                )
        return ntpath.normpath(ntpath.join(root, "data"))

    if target_platform == "darwin":
        home = str(env.get("HOME") or "").strip()
        if not (home and posixpath.isabs(home)) and use_host_home_fallback and os.name == "posix":
            cand = os.path.expanduser("~")
            if cand and posixpath.isabs(cand):
                home = cand
        if home and posixpath.isabs(home):
            return posixpath.normpath(
                posixpath.join(home, "Library", "Application Support", APP_DATA_DIR_NAME, "data")
            )
        return posixpath.normpath(posixpath.join(root, "data"))

    # Linux / other POSIX: XDG Base Directory Specification ($XDG_DATA_HOME は絶対パスのみ有効)
    xdg = str(env.get("XDG_DATA_HOME") or "").strip()
    if xdg and posixpath.isabs(xdg):
        return posixpath.normpath(posixpath.join(xdg, APP_DATA_DIR_NAME, "data"))
    home = str(env.get("HOME") or "").strip()
    if not (home and posixpath.isabs(home)) and use_host_home_fallback and os.name == "posix":
        cand = os.path.expanduser("~")
        if cand and posixpath.isabs(cand):
            home = cand
    if home and posixpath.isabs(home):
        return posixpath.normpath(posixpath.join(home, ".local", "share", APP_DATA_DIR_NAME, "data"))
    return posixpath.normpath(posixpath.join(root, "data"))


def resolve_data_dir_info(base_dir=None, environ=None, *, platform=None):
    """data ディレクトリと実行形態・自己更新可否メタ情報を一括解決して返す (Issue #231 Phase 1)。

    優先順位:
    1. 環境変数 OBS_WIDGETS_DATA_DIR（非空白）最優先
    2. `<base_dir>/.git`（ディレクトリまたは submodule ファイル）存在時 -> `<base_dir>/data`（自己更新無効）
    3. `<base_dir>/.obs-widgets-package.json`（通常ファイル・非 symlink）存在時 -> OS 標準データ領域（自己更新対象）
    4. それ以外（ソース展開・一時ディレクトリ） -> `<base_dir>/data`（自己更新無効）
    """
    root = BASE_DIR if base_dir is None else os.fspath(base_dir)
    use_host_home_fallback = environ is None
    env = os.environ if environ is None else environ
    target_platform = sys.platform if platform is None else str(platform)
    is_win = target_platform == "win32"
    path_mod = ntpath if is_win else posixpath

    install_mode = resolve_install_mode(root)
    self_update_supported = install_mode == "package"
    if self_update_supported:
        disabled_reason = ""
    elif install_mode == "dev":
        disabled_reason = "dev_git_worktree"
    else:
        disabled_reason = "not_packaged_build"

    raw = env.get(ENV_DATA_DIR)
    if raw is not None:
        stripped = str(raw).strip()
        if stripped:
            expanded = _expand_tilde_with_env(stripped, env, is_win=is_win)
            if path_mod.isabs(expanded):
                resolved = path_mod.normpath(expanded)
            else:
                resolved = path_mod.normpath(path_mod.join(root, expanded))
            return {
                "data_dir": resolved,
                "install_mode": install_mode,
                "data_dir_mode": "env",
                "self_update_supported": self_update_supported,
                "self_update_disabled_reason": disabled_reason,
            }

    if install_mode == "dev":
        return {
            "data_dir": path_mod.normpath(path_mod.join(root, "data")),
            "install_mode": install_mode,
            "data_dir_mode": "dev_local",
            "self_update_supported": False,
            "self_update_disabled_reason": disabled_reason,
        }

    if install_mode == "package":
        ext_dir = _resolve_os_external_data_dir(
            root,
            env,
            target_platform=target_platform,
            use_host_home_fallback=use_host_home_fallback,
        )
        return {
            "data_dir": ext_dir,
            "install_mode": install_mode,
            "data_dir_mode": "package_external",
            "self_update_supported": True,
            "self_update_disabled_reason": "",
        }

    return {
        "data_dir": path_mod.normpath(path_mod.join(root, "data")),
        "install_mode": install_mode,
        "data_dir_mode": "source_local",
        "self_update_supported": False,
        "self_update_disabled_reason": disabled_reason,
    }


def resolve_data_dir(base_dir=None, environ=None, *, platform=None):
    """設定・状態・ログを集約する data ディレクトリを解決する (Issue #153 / #231)。"""
    return resolve_data_dir_info(base_dir=base_dir, environ=environ, platform=platform)["data_dir"]


_DATA_DIR_INFO = resolve_data_dir_info()
DATA_DIR = _DATA_DIR_INFO["data_dir"]
INSTALL_MODE = _DATA_DIR_INFO["install_mode"]
DATA_DIR_MODE = _DATA_DIR_INFO["data_dir_mode"]
SELF_UPDATE_SUPPORTED = _DATA_DIR_INFO["self_update_supported"]
SELF_UPDATE_DISABLED_REASON = _DATA_DIR_INFO["self_update_disabled_reason"]


def _make_migrated_backup_path(path):
    """既存ファイルを上書きしない `.migrated` 退避パスを生成する。"""
    candidate = f"{path}.migrated"
    if not os.path.lexists(candidate):
        return candidate
    stamp = time.strftime("%Y%m%d%H%M%S")
    candidate = f"{path}.migrated-{stamp}"
    if not os.path.lexists(candidate):
        return candidate
    seq = 1
    while True:
        numbered = f"{candidate}-{seq}"
        if not os.path.lexists(numbered):
            return numbered
        seq += 1


def _same_path(path_a, path_b):
    try:
        return os.path.abspath(path_a) == os.path.abspath(path_b)
    except OSError:
        return False


def _dir_has_any_file(path):
    """ディレクトリ配下に再帰的にファイルが 1 つ以上存在すれば True を返す。"""
    if not os.path.isdir(path):
        return False
    for _root, _dirs, files in os.walk(path):
        if files:
            return True
    return False


def _atomic_copy_file(src_path, dst_path):
    """src_path を dst_path へ一時ファイル経由で原子的にコピーする。"""
    parent = os.path.dirname(os.path.abspath(dst_path))
    os.makedirs(parent, exist_ok=True)
    with open(src_path, "rb") as f:
        raw = f.read()
    src_mode = None
    if os.name == "posix":
        try:
            src_mode = stat.S_IMODE(os.stat(src_path).st_mode)
        except OSError:
            src_mode = None
    tmp_path = f"{dst_path}.migrate.tmp.{threading.get_ident()}"
    try:
        with open(tmp_path, "wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        if os.name == "posix" and src_mode is not None:
            try:
                os.chmod(tmp_path, src_mode)
            except OSError:
                pass
        os.replace(tmp_path, dst_path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise


def migrate_legacy_file(legacy_path, target_path):
    """旧パスのファイルを data/ 配下の正本へ一本化する (Issue #153)。

    - 旧ファイルのみ存在: data/ へ原子的にコピーし、旧ファイルを `.migrated` へリネームする。
      コピー失敗時は旧ファイルに触れず元の内容を保護する。
    - 両方存在（異常系）: data/ 側を正本として上書きせず、旧ファイルを `.migrated` へ退避リネームして併存を解消する。
    - 旧ファイルが存在しない場合: 何もしない。

    戻り値: "migrated" | "deduplicated" | "noop" | "error"
    """
    if not legacy_path or not target_path or _same_path(legacy_path, target_path):
        return "noop"
    if not os.path.isfile(legacy_path):
        return "noop"
    with _MIGRATION_LOCK:
        if not os.path.isfile(legacy_path):
            return "noop"
        target_exists = os.path.exists(target_path)
        if not target_exists:
            try:
                _atomic_copy_file(legacy_path, target_path)
            except Exception as exc:
                print(
                    f"[data-migration] 移行に失敗したため旧ファイルを保持します"
                    f" ({os.path.basename(legacy_path)}: {type(exc).__name__})",
                    file=sys.stderr,
                )
                return "error"
            backup_path = _make_migrated_backup_path(legacy_path)
            try:
                os.replace(legacy_path, backup_path)
                print(
                    f"[data-migration] 旧ファイルを data/ へ移行しました: "
                    f"{os.path.basename(legacy_path)} -> {os.path.basename(backup_path)}"
                )
            except OSError as exc:
                print(
                    f"[data-migration] 移行後の旧ファイル退避に失敗しました"
                    f" ({os.path.basename(legacy_path)}: {type(exc).__name__})",
                    file=sys.stderr,
                )
            return "migrated"

        # 両方存在する異常系: data/ 側を正本として維持し、旧ファイルのみ退避リネーム
        backup_path = _make_migrated_backup_path(legacy_path)
        try:
            os.replace(legacy_path, backup_path)
            print(
                f"[data-migration] 併存していた旧ファイルを退避しました (data/ を正本として維持): "
                f"{os.path.basename(legacy_path)} -> {os.path.basename(backup_path)}"
            )
            return "deduplicated"
        except OSError as exc:
            print(
                f"[data-migration] 併存していた旧ファイルの退避に失敗しました"
                f" ({os.path.basename(legacy_path)}: {type(exc).__name__})",
                file=sys.stderr,
            )
            return "error"


def migrate_legacy_dir(legacy_dir, target_dir):
    """旧パス配下のディレクトリ (logs / certs / PngTuber/images 等) を data/ へ一本化する (Issue #153)。

    - 旧ディレクトリのみにファイルが存在: 全ファイルを data/ 側へ原子的にコピーし、
      全件成功後に旧ディレクトリを `.migrated` へリネームする。失敗時は旧ディレクトリを保持する。
    - 両方にファイルが存在（異常系）: data/ 側を正本として一切上書きせず、
      旧ディレクトリを `.migrated` へ退避リネームして併存を解消する。
    - 旧ディレクトリが存在しない、または空の場合: 何もしない。

    戻り値: "migrated" | "deduplicated" | "noop" | "error"
    """
    if not legacy_dir or not target_dir or _same_path(legacy_dir, target_dir):
        return "noop"
    if not os.path.isdir(legacy_dir):
        return "noop"
    with _MIGRATION_LOCK:
        if not os.path.isdir(legacy_dir) or not _dir_has_any_file(legacy_dir):
            return "noop"
        target_has_files = _dir_has_any_file(target_dir)
        if not target_has_files:
            norm_target = os.path.normpath(os.path.abspath(target_dir))
            parent_dir = os.path.dirname(norm_target)
            target_basename = os.path.basename(norm_target) or "target"
            staging_dir = None
            empty_backup_dir = None
            try:
                os.makedirs(parent_dir, exist_ok=True)
                staging_dir = tempfile.mkdtemp(
                    prefix=f".{target_basename}.migrate.tmp.",
                    dir=parent_dir,
                )
                for root, _dirs, files in os.walk(legacy_dir):
                    rel_root = os.path.relpath(root, legacy_dir)
                    for fname in files:
                        src_file = os.path.join(root, fname)
                        if not os.path.isfile(src_file):
                            continue
                        dst_file = (
                            os.path.join(staging_dir, fname)
                            if rel_root == "."
                            else os.path.join(staging_dir, rel_root, fname)
                        )
                        _atomic_copy_file(src_file, dst_file)

                if os.path.isdir(norm_target) and not os.path.islink(norm_target):
                    empty_backup_dir = f"{staging_dir}.empty"
                    os.rename(norm_target, empty_backup_dir)
                try:
                    os.rename(staging_dir, norm_target)
                    staging_dir = None
                except Exception:
                    if empty_backup_dir is not None and os.path.isdir(empty_backup_dir):
                        try:
                            os.rename(empty_backup_dir, norm_target)
                            empty_backup_dir = None
                        except OSError:
                            pass
                    raise
                if empty_backup_dir is not None:
                    shutil.rmtree(empty_backup_dir, ignore_errors=True)
            except Exception as exc:
                if staging_dir is not None and os.path.exists(staging_dir):
                    shutil.rmtree(staging_dir, ignore_errors=True)
                print(
                    f"[data-migration] ディレクトリ移行に失敗したため旧ディレクトリを保持します"
                    f" ({os.path.basename(legacy_dir)}: {type(exc).__name__})",
                    file=sys.stderr,
                )
                return "error"
            backup_dir = _make_migrated_backup_path(legacy_dir)
            try:
                os.rename(legacy_dir, backup_dir)
                print(
                    f"[data-migration] 旧ディレクトリを data/ へ移行しました: "
                    f"{os.path.basename(legacy_dir)} -> {os.path.basename(backup_dir)}"
                )
            except OSError as exc:
                print(
                    f"[data-migration] 移行後の旧ディレクトリ退避に失敗しました"
                    f" ({os.path.basename(legacy_dir)}: {type(exc).__name__})",
                    file=sys.stderr,
                )
            return "migrated"

        # 両方にファイルが存在する異常系: data/ 側を正本として維持し、旧ディレクトリのみ退避リネーム
        backup_dir = _make_migrated_backup_path(legacy_dir)
        try:
            os.rename(legacy_dir, backup_dir)
            print(
                f"[data-migration] 併存していた旧ディレクトリを退避しました (data/ を正本として維持): "
                f"{os.path.basename(legacy_dir)} -> {os.path.basename(backup_dir)}"
            )
            return "deduplicated"
        except OSError as exc:
            print(
                f"[data-migration] 併存していた旧ディレクトリの退避に失敗しました"
                f" ({os.path.basename(legacy_dir)}: {type(exc).__name__})",
                file=sys.stderr,
            )
            return "error"


def resolve_data_file(filename, *, data_dir=None, legacy_path=None, migrate=True):
    """data/ 配下の正本ファイルパスを返す。必要に応じ旧パスから初回移行する。"""
    base_data_dir = DATA_DIR if data_dir is None else data_dir
    target_path = os.path.join(base_data_dir, filename)
    if migrate:
        src = os.path.join(BASE_DIR, filename) if legacy_path is None else legacy_path
        if src:
            migrate_legacy_file(src, target_path)
    return target_path


def resolve_data_subdir(subdir, *, data_dir=None, legacy_dir=None, migrate=True):
    """data/ 配下の正本サブディレクトリパスを返す。必要に応じ旧パスから初回移行する。"""
    base_data_dir = DATA_DIR if data_dir is None else data_dir
    target_dir = os.path.join(base_data_dir, subdir)
    if migrate:
        src = os.path.join(BASE_DIR, subdir) if legacy_dir is None else legacy_dir
        if src:
            migrate_legacy_dir(src, target_dir)
    return target_dir


def resolve_log_dir(*, data_dir=None, legacy_dir=None, migrate=True):
    """ログ出力先の正本ディレクトリ (`data/logs`) を返す。"""
    return resolve_data_subdir("logs", data_dir=data_dir, legacy_dir=legacy_dir, migrate=migrate)


# TLS (Issue #94 フェーズ1 / Issue #153 data/ 集約)。
# 証明書と秘密鍵の両方が data/certs/ に置かれた場合のみ、server.py が HTTPS リスナー
# (TLS_PORT) を追加で起動する。旧 certs/ のみ存在する場合は初回に data/certs/ へ移行する。
TLS_CERTS_DIR = os.path.join(DATA_DIR, "certs")
LEGACY_TLS_CERTS_DIR = os.path.join(BASE_DIR, "certs")
TLS_CERT_FILE = os.path.join(TLS_CERTS_DIR, "tls-cert.pem")
TLS_KEY_FILE = os.path.join(TLS_CERTS_DIR, "tls-key.pem")
_DEFAULT_TLS_CERT_FILE = TLS_CERT_FILE
_DEFAULT_TLS_KEY_FILE = TLS_KEY_FILE


def ensure_tls_certs_migrated():
    """旧 certs/ が存在する場合に data/certs/ へ移行する。"""
    if TLS_CERT_FILE == _DEFAULT_TLS_CERT_FILE and TLS_KEY_FILE == _DEFAULT_TLS_KEY_FILE:
        migrate_legacy_dir(LEGACY_TLS_CERTS_DIR, TLS_CERTS_DIR)


def is_tls_configured(cert_file=None, key_file=None, *, migrate=True):
    """証明書と秘密鍵の両方が存在し、TLS リスナーが有効になる構成かを返す。"""
    if cert_file is None and key_file is None:
        if migrate:
            ensure_tls_certs_migrated()
        elif TLS_CERT_FILE == _DEFAULT_TLS_CERT_FILE and TLS_KEY_FILE == _DEFAULT_TLS_KEY_FILE:
            legacy_cert = os.path.join(LEGACY_TLS_CERTS_DIR, os.path.basename(TLS_CERT_FILE))
            legacy_key = os.path.join(LEGACY_TLS_CERTS_DIR, os.path.basename(TLS_KEY_FILE))
            if os.path.isfile(legacy_cert) and os.path.isfile(legacy_key):
                return True
    resolved_cert = TLS_CERT_FILE if cert_file is None else cert_file
    resolved_key = TLS_KEY_FILE if key_file is None else key_file
    return os.path.isfile(resolved_cert) and os.path.isfile(resolved_key)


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


PORT, TLS_PORT = resolve_ports(tls_enabled=is_tls_configured(migrate=False))

OBS_WS_UPSTREAM_HOST = "127.0.0.1"
OBS_WS_UPSTREAM_PORT = 4455
CONFIG_FILE = os.path.join(DATA_DIR, "twitch_config.json")
LEGACY_CONFIG_FILE = os.path.join(BASE_DIR, "twitch_config.json")
_DEFAULT_CONFIG_FILE = CONFIG_FILE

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

# 配信準備ボード Phase 2（Twitch 固定コメント投稿・ピン留め）用の任意スコープ。
# REQUIRED_SCOPES とは分離し、既存利用者の missing_scopes 判定や接続テストを破壊しない。
OPTIONAL_PINNED_COMMENT_SCOPES = [
    "user:write:chat",
    "moderator:manage:chat_messages",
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
    "hide_after_sec": 0,      # 0 = 消さない（常時表示）、正数の場合は秒数後にフェードアウト
    "hide_emote_only": False, # True = スタンプ(エモート)のみのコメントを通常オーバーレイで非表示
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


_CONFIG_CACHE = {"key": None, "value": None, "status": None, "explicit_enabled_widgets": None}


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
    if CONFIG_FILE == _DEFAULT_CONFIG_FILE:
        migrate_legacy_file(LEGACY_CONFIG_FILE, CONFIG_FILE)
    key = _config_file_key()
    cached = _CONFIG_CACHE["value"]
    cached_status = _CONFIG_CACHE.get("status")
    cached_explicit = _CONFIG_CACHE.get("explicit_enabled_widgets")
    if (
        cached is not None
        and cached_status is not None
        and cached_explicit is not None
        and _CONFIG_CACHE["key"] == key
    ):
        return
    fresh, status, explicit_enabled = _load_twitch_config_uncached_with_meta()
    _CONFIG_CACHE["key"] = key
    _CONFIG_CACHE["value"] = fresh
    _CONFIG_CACHE["status"] = status
    _CONFIG_CACHE["explicit_enabled_widgets"] = explicit_enabled


def load_twitch_config():
    with _CONFIG_LOCK:
        _ensure_config_loaded_locked()
        return copy.deepcopy(_CONFIG_CACHE["value"])


def get_twitch_config_status():
    """twitch_config.json の読込状態を構造化辞書で返す（防御コピー、自動回復対応）。"""
    with _CONFIG_LOCK:
        _ensure_config_loaded_locked()
        return copy.deepcopy(_CONFIG_CACHE["status"])


def get_explicit_enabled_widgets():
    """twitch_config.json に明示保存されていた enabled_widgets の真偽値マップを返す（防御コピー）。"""
    with _CONFIG_LOCK:
        _ensure_config_loaded_locked()
        return dict(_CONFIG_CACHE["explicit_enabled_widgets"])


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


_OBS_NAME_CONFIG_FIELDS = (
    "obs_scene_names",
    "obs_media_sources",
    "obs_filter_names",
    "obs_audio_sources",
)
_DISALLOWED_MAP_KEYS = frozenset({"__proto__", "constructor", "prototype"})
MAX_OBS_NAME_MAP_ENTRIES = 64
MAX_OBS_NAME_KEY_LEN = 64
MAX_OBS_NAME_VALUE_LEN = 200
MAX_STREAMER_NAME_LEN = 100
MAX_OBS_PASSWORD_LEN = 256
MAX_CUSTOM_CSS_LEN = 4000
MAX_TICKER_TEXT_LEN = 500
MAX_TICKER_PRESETS = 20
MAX_TICKER_PRESET_LABEL_LEN = 40
MAX_TICKER_BADGE_LEN = 24
DEFAULT_TICKER_PRESET_COUNT = 4
MIN_TICKER_LIVE_SLOTS = 1
MAX_TICKER_LIVE_SLOTS = 5
TICKER_LIVE_SCENE_KEYS = ("liveMain", "liveChat", "live3", "live4", "live5")
PUBLIC_TICKER_SCENE_KEYS = (
    "starting",
    "liveMain",
    "liveChat",
    "live3",
    "live4",
    "live5",
    "intermission",
    "ending",
)
TICKER_SCENE_MAP_KEYS = ("starting", "live", "intermission", "ending")

KNOWN_WIDGET_IDS = (
    "comment_viewer",
    "png_avatar",
    "voice_command",
    "screen_share_annotate",
    "clock",
    "ticker",
    "stamp_alert",
    "midi_keyboard",
    "end_roll",
)

DEFAULT_ENABLED_WIDGETS = {
    "comment_viewer": True,
    "png_avatar": False,
    "voice_command": False,
    "screen_share_annotate": False,
    "clock": True,
    "ticker": True,
    "stamp_alert": False,
    "midi_keyboard": False,
    "end_roll": False,
}

WIDGET_STYLE_KEYS = ("clock", "ticker", "stamp_alert", "comment_viewer")

DEFAULT_WIDGET_STYLES = {
    "clock": {
        "preset": "default",
        "text_color": "#ffffff",
        "accent_color": "#ffffff",
        "bg_color": "#12121a",
        "bg_opacity": 0.82,
        "date_font_size": 28,
        "time_font_size": 46,
        "border_radius": 14,
        "position": "center",
        "custom_css": "",
    },
    "ticker": {
        "preset": "default",
        "text_color": "#ffffff",
        "accent_color": "#a970ff",
        "bg_color": "#0f0f14",
        "bg_opacity": 0.75,
        "font_size": 46,
        "bar_height": 56,
        "position": "bottom",
        "badge_text": "INFO",
        "custom_css": "",
    },
    "stamp_alert": {
        "preset": "default",
        "stamp_size": 130,
        "stop_left": 60,
        "position": "left",
        "duration_sec": 6.2,
        "shadow_opacity": 0.85,
        "custom_css": "",
    },
    "comment_viewer": {
        "preset": "default",
        "font_size": 18,
        "text_color": "#ffffff",
        "bg_color": "#0f172a",
        "bg_opacity": 0.78,
        "accent_color": "#a855f7",
        "custom_css": "",
    },
}

_HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
_DANGEROUS_CSS_PATTERNS = (
    re.compile(r"@\s*import\b", re.IGNORECASE),
    re.compile(r"\burl\s*\(", re.IGNORECASE),
    re.compile(r"\bexpression\s*\(", re.IGNORECASE),
    re.compile(r"\bjavascript\s*:", re.IGNORECASE),
    re.compile(r"\bvbscript\s*:", re.IGNORECASE),
    re.compile(r"\bbehavior\s*:", re.IGNORECASE),
    re.compile(r"-moz-binding\s*:", re.IGNORECASE),
    re.compile(r"<\s*/\s*style", re.IGNORECASE),
    re.compile(r"<\s*script", re.IGNORECASE),
)

_WIDGET_STYLE_SCHEMAS = {
    "clock": {
        "preset": ("enum", ("default", "minimal", "neon", "pastel")),
        "text_color": ("color",),
        "accent_color": ("color",),
        "bg_color": ("color",),
        "bg_opacity": ("float", 0.0, 1.0),
        "date_font_size": ("int", 12, 96),
        "time_font_size": ("int", 16, 140),
        "border_radius": ("int", 0, 48),
        "position": ("enum", ("center", "top-left", "top-right", "bottom-left", "bottom-right")),
        "custom_css": ("css",),
    },
    "ticker": {
        "preset": ("enum", ("default", "minimal", "neon", "warm")),
        "text_color": ("color",),
        "accent_color": ("color",),
        "bg_color": ("color",),
        "bg_opacity": ("float", 0.0, 1.0),
        "font_size": ("int", 16, 96),
        "bar_height": ("int", 32, 140),
        "position": ("enum", ("bottom", "top")),
        "badge_text": ("str", MAX_TICKER_BADGE_LEN),
        "custom_css": ("css",),
    },
    "stamp_alert": {
        "preset": ("enum", ("default", "compact", "big", "minimal")),
        "stamp_size": ("int", 48, 360),
        "stop_left": ("int", 0, 600),
        "position": ("enum", ("left", "right")),
        "duration_sec": ("float", 2.0, 15.0),
        "shadow_opacity": ("float", 0.0, 1.0),
        "custom_css": ("css",),
    },
    "comment_viewer": {
        "preset": ("enum", ("default", "comic")),
        "font_size": ("int", 12, 48),
        "text_color": ("color",),
        "bg_color": ("color",),
        "bg_opacity": ("float", 0.0, 1.0),
        "accent_color": ("color",),
        "custom_css": ("css",),
    },
}


def _has_control_chars(text):
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text)


def validate_obs_ws_port(value):
    """OBS WebSocket ポート番号を厳密に検証する (1〜65535 の整数、bool 不可)。"""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("obs_ws_port は 1〜65535 の整数で指定してください")
    if value < 1 or value > 65535:
        raise ValueError("obs_ws_port は 1〜65535 の範囲で指定してください")
    return value


def validate_obs_name_map(
    value,
    field_name,
    *,
    max_entries=MAX_OBS_NAME_MAP_ENTRIES,
    max_key_len=MAX_OBS_NAME_KEY_LEN,
    max_value_len=MAX_OBS_NAME_VALUE_LEN,
):
    """OBS シーン名・ソース名・フィルタ名マップを型・件数・長さ付きで検証する。"""
    if not isinstance(value, dict):
        raise ValueError(f"{field_name} は JSON オブジェクトで指定してください")
    if len(value) > max_entries:
        raise ValueError(f"{field_name} は最大 {max_entries} 件までです")
    normalized = {}
    for raw_k, raw_v in value.items():
        if not isinstance(raw_k, str):
            raise ValueError(f"{field_name} のキーは文字列で指定してください")
        if _has_control_chars(raw_k):
            raise ValueError(f"{field_name} のキーに制御文字は使用できません")
        key = raw_k.strip()
        if not key:
            raise ValueError(f"{field_name} に空のキーは指定できません")
        if len(key) > max_key_len:
            raise ValueError(f"{field_name} のキーは {max_key_len} 文字以内で指定してください")
        if key in _DISALLOWED_MAP_KEYS:
            raise ValueError(f"{field_name} に予約キーは指定できません: {key}")
        if key in normalized:
            raise ValueError(f"{field_name} のキーが重複しています: {key}")
        if not isinstance(raw_v, str):
            raise ValueError(f"{field_name}.{key} の値は文字列で指定してください")
        if _has_control_chars(raw_v):
            raise ValueError(f"{field_name}.{key} に制御文字は使用できません")
        val = raw_v.strip()
        if len(val) > max_value_len:
            raise ValueError(f"{field_name}.{key} は {max_value_len} 文字以内で指定してください")
        normalized[key] = val
    return normalized


def validate_streamer_name(value, *, max_len=MAX_STREAMER_NAME_LEN):
    """配信者表示名 (streamer_name) を検証する。"""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("streamer_name は文字列で指定してください")
    if _has_control_chars(value):
        raise ValueError("streamer_name に制御文字は使用できません")
    cleaned = value.strip()
    if len(cleaned) > max_len:
        raise ValueError(f"streamer_name は {max_len} 文字以内で指定してください")
    return cleaned


def validate_obs_password(value, *, max_len=MAX_OBS_PASSWORD_LEN):
    """OBS WebSocket パスワードを型・長さ・制御文字について検証する。"""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("obs_password は文字列で指定してください")
    if _has_control_chars(value):
        raise ValueError("obs_password に制御文字は使用できません")
    if len(value) > max_len:
        raise ValueError(f"obs_password は {max_len} 文字以内で指定してください")
    return value


def _has_css_control_chars(text):
    return any((ord(ch) < 0x20 and ch not in ("\n", "\r", "\t")) or ord(ch) == 0x7F for ch in text)


def validate_hex_color(value, field_name):
    """16進カラーコード (#RGB または #RRGGBB) を検証し小文字 #rrggbb に正規化する。"""
    if not isinstance(value, str):
        raise ValueError(f"{field_name} は #RRGGBB 形式の文字列で指定してください")
    cleaned = value.strip()
    if not _HEX_COLOR_RE.match(cleaned):
        raise ValueError(f"{field_name} は #RGB または #RRGGBB 形式で指定してください")
    if len(cleaned) == 4:
        return "#" + "".join(ch * 2 for ch in cleaned[1:]).lower()
    return cleaned.lower()


def validate_custom_css(value, field_name="custom_css"):
    """カスタム CSS を型・長さ・制御文字・危険構文について検証する。"""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{field_name} は文字列で指定してください")
    if _has_css_control_chars(value):
        raise ValueError(f"{field_name} に制御文字は使用できません")
    if len(value) > MAX_CUSTOM_CSS_LEN:
        raise ValueError(f"{field_name} は {MAX_CUSTOM_CSS_LEN} 文字以内で指定してください")
    for pat in _DANGEROUS_CSS_PATTERNS:
        if pat.search(value):
            raise ValueError(f"{field_name} に許可されていない構文が含まれています")
    return value


def validate_wizard_completed(value):
    """wizard_completed を厳密な真偽値として検証する (文字列 'false' 等を拒否)。"""
    if not isinstance(value, bool):
        raise ValueError("wizard_completed は真偽値 (true/false) で指定してください")
    return value


def validate_enabled_widgets(value):
    """enabled_widgets マップを検証する (未知ID・非bool値を拒否)。"""
    if not isinstance(value, dict):
        raise ValueError("enabled_widgets は JSON オブジェクトで指定してください")
    normalized = {}
    known_set = frozenset(KNOWN_WIDGET_IDS)
    for k, v in value.items():
        if not isinstance(k, str) or k not in known_set:
            raise ValueError(f"enabled_widgets に未知の機能IDが含まれています: {k}")
        if not isinstance(v, bool):
            raise ValueError(f"enabled_widgets.{k} は真偽値 (true/false) で指定してください")
        normalized[k] = v
    return normalized


def _validate_single_style_field(widget_key, key, raw_val, spec):
    field_name = f"widget_styles.{widget_key}.{key}"
    kind = spec[0]
    if kind == "color":
        return validate_hex_color(raw_val, field_name)
    if kind == "enum":
        allowed = spec[1]
        if not isinstance(raw_val, str) or raw_val not in allowed:
            raise ValueError(f"{field_name} は {', '.join(allowed)} のいずれかで指定してください")
        return raw_val
    if kind == "int":
        lo, hi = spec[1], spec[2]
        if isinstance(raw_val, bool) or not isinstance(raw_val, int):
            raise ValueError(f"{field_name} は整数で指定してください")
        if raw_val < lo or raw_val > hi:
            raise ValueError(f"{field_name} は {lo}〜{hi} の範囲で指定してください")
        return raw_val
    if kind == "float":
        lo, hi = spec[1], spec[2]
        if isinstance(raw_val, bool) or not isinstance(raw_val, (int, float)):
            raise ValueError(f"{field_name} は数値で指定してください")
        fval = float(raw_val)
        if not math.isfinite(fval) or fval < lo or fval > hi:
            raise ValueError(f"{field_name} は {lo}〜{hi} の範囲で指定してください")
        return round(fval, 3)
    if kind == "str":
        max_len = spec[1]
        if raw_val is None:
            return ""
        if not isinstance(raw_val, str):
            raise ValueError(f"{field_name} は文字列で指定してください")
        if _has_control_chars(raw_val):
            raise ValueError(f"{field_name} に制御文字は使用できません")
        cleaned = raw_val.strip()
        if len(cleaned) > max_len:
            raise ValueError(f"{field_name} は {max_len} 文字以内で指定してください")
        return cleaned
    if kind == "css":
        return validate_custom_css(raw_val, field_name)
    raise ValueError(f"不明な検証ルールです: {field_name}")


def validate_widget_styles(value):
    """widget_styles (clock / ticker / stamp_alert / comment_viewer) を厳密に検証する。"""
    if not isinstance(value, dict):
        raise ValueError("widget_styles は JSON オブジェクトで指定してください")
    normalized = {}
    for wkey, wval in value.items():
        if not isinstance(wkey, str) or wkey not in _WIDGET_STYLE_SCHEMAS:
            raise ValueError(f"widget_styles に未対応のウィジェットが含まれています: {wkey}")
        if not isinstance(wval, dict):
            raise ValueError(f"widget_styles.{wkey} は JSON オブジェクトで指定してください")
        schema = _WIDGET_STYLE_SCHEMAS[wkey]
        cleaned_w = {}
        for k, raw_v in wval.items():
            if not isinstance(k, str) or k not in schema:
                raise ValueError(f"widget_styles.{wkey} に未対応の項目が含まれています: {k}")
            cleaned_w[k] = _validate_single_style_field(wkey, k, raw_v, schema[k])
        normalized[wkey] = cleaned_w
    return normalized


DEFAULT_KEYBOARD_BGM_FADE_MS = 1200
MIN_KEYBOARD_BGM_FADE_MS = 0
MAX_KEYBOARD_BGM_FADE_MS = 10000
KEYBOARD_BGM_FADE_CONFIG_KEYS = (
    "keyboard_bgm_fade_out_ms",
    "keyboard_bgm_fade_in_ms",
)


def validate_keyboard_bgm_fade_ms(value, field_name="keyboard_bgm_fade_ms"):
    """KeyboardVisualizer の BGM フェード時間 (ms, 0〜10000 整数) を検証する (Issue #218)。"""
    if value is None:
        return DEFAULT_KEYBOARD_BGM_FADE_MS
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(
            f"{field_name} は {MIN_KEYBOARD_BGM_FADE_MS}〜{MAX_KEYBOARD_BGM_FADE_MS} の整数で指定してください"
        )
    if value < MIN_KEYBOARD_BGM_FADE_MS or value > MAX_KEYBOARD_BGM_FADE_MS:
        raise ValueError(
            f"{field_name} は {MIN_KEYBOARD_BGM_FADE_MS}〜{MAX_KEYBOARD_BGM_FADE_MS} の整数で指定してください"
        )
    return value


def validate_ticker_speed(value):
    """お知らせバーのスクロール速度 (px/秒) を検証する。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("ticker_speed は 10〜400 の数値で指定してください")
    fval = float(value)
    if not math.isfinite(fval) or fval < 10 or fval > 400:
        raise ValueError("ticker_speed は 10〜400 の範囲で指定してください")
    return int(round(fval))


def validate_current_ticker(value):
    """お知らせバーの表示テキストを検証する。"""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("current_ticker は文字列で指定してください")
    if _has_control_chars(value):
        raise ValueError("current_ticker に制御文字は使用できません")
    cleaned = value.strip()
    if len(cleaned) > MAX_TICKER_TEXT_LEN:
        raise ValueError(f"current_ticker は {MAX_TICKER_TEXT_LEN} 文字以内で指定してください")
    return cleaned


def validate_ticker_presets(value):
    """お知らせバーの定型文プリセット一覧を検証する。"""
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("ticker_presets は配列で指定してください")
    if len(value) > MAX_TICKER_PRESETS:
        raise ValueError(f"ticker_presets は最大 {MAX_TICKER_PRESETS} 件までです")
    normalized = []
    for idx, item in enumerate(value):
        if not isinstance(item, dict):
            raise ValueError(f"ticker_presets[{idx}] は JSON オブジェクトで指定してください")
        raw_label = item.get("label", "")
        raw_msg = item.get("msg", "")
        if not isinstance(raw_label, str) or not isinstance(raw_msg, str):
            raise ValueError(f"ticker_presets[{idx}] の label / msg は文字列で指定してください")
        if _has_control_chars(raw_label) or _has_control_chars(raw_msg):
            raise ValueError(f"ticker_presets[{idx}] に制御文字は使用できません")
        label = raw_label.strip()
        msg = raw_msg.strip()
        if len(label) > MAX_TICKER_PRESET_LABEL_LEN:
            raise ValueError(f"ticker_presets[{idx}].label は {MAX_TICKER_PRESET_LABEL_LEN} 文字以内で指定してください")
        if len(msg) > MAX_TICKER_TEXT_LEN:
            raise ValueError(f"ticker_presets[{idx}].msg は {MAX_TICKER_TEXT_LEN} 文字以内で指定してください")
        normalized.append({"label": label, "msg": msg})
    return normalized


def validate_public_obs_scene_names_unique(scene_names):
    """公開 8 スロット (starting / liveMain / liveChat / live3..5 / intermission / ending) の
    非空シーン名重複を検証する。空文字と非公開キー (verticalMain 等) は重複対象外。"""
    if not isinstance(scene_names, dict):
        return
    seen = {}
    for key in PUBLIC_TICKER_SCENE_KEYS:
        raw_val = scene_names.get(key)
        if not isinstance(raw_val, str):
            continue
        val = raw_val.strip()
        if not val:
            continue
        if val in seen:
            raise ValueError(
                f"obs_scene_names に同じシーン名「{val}」が複数スロットへ設定されています "
                f"({seen[val]}, {key})"
            )
        seen[val] = key


def _validate_ticker_scene_index(raw_val, field_name, limit):
    if raw_val is None:
        return None
    if isinstance(raw_val, bool) or not isinstance(raw_val, int):
        raise ValueError(f"{field_name} は 0 以上の整数または null で指定してください")
    if raw_val < 0 or raw_val >= limit:
        raise ValueError(f"{field_name} のプリセット番号が範囲外です ({raw_val})")
    return raw_val


def validate_ticker_scene_map(value, *, preset_count=None):
    """お知らせバーのシーン連動プリセット割り当て (ticker_scene_map) を厳密に検証する。"""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("ticker_scene_map は JSON オブジェクトまたは null で指定してください")
    allowed = frozenset(TICKER_SCENE_MAP_KEYS)
    for k in value.keys():
        if not isinstance(k, str) or k not in allowed:
            raise ValueError(f"ticker_scene_map に未対応のキーが含まれています: {k}")
    limit = MAX_TICKER_PRESETS if preset_count is None else min(int(preset_count), MAX_TICKER_PRESETS)
    if "live" not in value or not isinstance(value["live"], list):
        raise ValueError(
            f"ticker_scene_map.live は {MIN_TICKER_LIVE_SLOTS}〜{MAX_TICKER_LIVE_SLOTS} 件の配列で指定してください"
        )
    raw_live = value["live"]
    if len(raw_live) < MIN_TICKER_LIVE_SLOTS or len(raw_live) > MAX_TICKER_LIVE_SLOTS:
        raise ValueError(
            f"ticker_scene_map.live は {MIN_TICKER_LIVE_SLOTS}〜{MAX_TICKER_LIVE_SLOTS} 件で指定してください"
        )
    return {
        "starting": _validate_ticker_scene_index(value.get("starting"), "ticker_scene_map.starting", limit),
        "live": [
            _validate_ticker_scene_index(item, f"ticker_scene_map.live[{i}]", limit)
            for i, item in enumerate(raw_live)
        ],
        "intermission": _validate_ticker_scene_index(
            value.get("intermission"), "ticker_scene_map.intermission", limit
        ),
        "ending": _validate_ticker_scene_index(value.get("ending"), "ticker_scene_map.ending", limit),
    }


def _sanitize_loaded_ticker_scene_map(raw_map, preset_count):
    """読込時の壊れた ticker_scene_map を要素単位で安全に正規化する (T4)。"""
    if raw_map is None:
        return None
    if not isinstance(raw_map, dict):
        print(
            "[config] Invalid ticker_scene_map (expected JSON object); ignoring",
            file=sys.stderr,
        )
        return None
    limit = min(max(int(preset_count), 0), MAX_TICKER_PRESETS)
    issues = []
    allowed = frozenset(TICKER_SCENE_MAP_KEYS)
    for k in raw_map.keys():
        if not isinstance(k, str) or k not in allowed:
            issues.append(f"unknown_key={k!r}")

    def _clean_idx(val, label):
        if val is None:
            return None
        if isinstance(val, bool) or not isinstance(val, int) or val < 0 or val >= limit:
            issues.append(f"{label}={val!r}")
            return None
        return val

    starting = _clean_idx(raw_map.get("starting"), "starting")
    intermission = _clean_idx(raw_map.get("intermission"), "intermission")
    ending = _clean_idx(raw_map.get("ending"), "ending")

    raw_live = raw_map.get("live")
    if not isinstance(raw_live, list) or len(raw_live) == 0:
        issues.append(f"live={raw_live!r}")
        fallback_idx = 1 if 1 < limit else None
        live = [fallback_idx, fallback_idx]
    else:
        trimmed_live = raw_live
        if len(trimmed_live) > MAX_TICKER_LIVE_SLOTS:
            issues.append(f"live_len={len(trimmed_live)}")
            trimmed_live = trimmed_live[:MAX_TICKER_LIVE_SLOTS]
        live = [_clean_idx(v, f"live[{i}]") for i, v in enumerate(trimmed_live)]

    if issues:
        print(
            f"[config] Sanitized invalid ticker_scene_map fields: {', '.join(issues)}",
            file=sys.stderr,
        )
    return {
        "starting": starting,
        "live": live,
        "intermission": intermission,
        "ending": ending,
    }


def _clamp_ticker_scene_map_to_preset_count(raw_map, preset_count):
    """ticker_presets 単独更新時に範囲外となった既存 ticker_scene_map インデックスを None へクランプする。"""
    if not isinstance(raw_map, dict):
        return raw_map
    limit = min(max(int(preset_count), 0), MAX_TICKER_PRESETS)

    def _clamp_idx(val):
        if val is None:
            return None
        if isinstance(val, bool) or not isinstance(val, int) or val < 0 or val >= limit:
            return None
        return val

    clamped = copy.deepcopy(raw_map)
    for k in ("starting", "intermission", "ending"):
        if k in clamped:
            clamped[k] = _clamp_idx(clamped[k])
    if isinstance(clamped.get("live"), list):
        clamped["live"] = [_clamp_idx(v) for v in clamped["live"]]
    return clamped


def validate_client_obs_config_updates(data):
    """クライアントからの OBS 共通設定・管理画面設定更新を検証・正規化した新しい辞書を返す。"""
    if not isinstance(data, dict):
        return data
    validated = dict(data)
    if "obs_ws_port" in validated:
        validated["obs_ws_port"] = validate_obs_ws_port(validated["obs_ws_port"])
    for field in _OBS_NAME_CONFIG_FIELDS:
        if field in validated:
            validated[field] = validate_obs_name_map(validated[field], field)
    if "obs_scene_names" in validated:
        validate_public_obs_scene_names_unique(validated["obs_scene_names"])
    if "streamer_name" in validated:
        validated["streamer_name"] = validate_streamer_name(validated["streamer_name"])
    if "obs_password" in validated:
        validated["obs_password"] = validate_obs_password(validated["obs_password"])
    if "wizard_completed" in validated:
        validated["wizard_completed"] = validate_wizard_completed(validated["wizard_completed"])
    if "enabled_widgets" in validated:
        validated["enabled_widgets"] = validate_enabled_widgets(validated["enabled_widgets"])
    if "widget_styles" in validated:
        validated["widget_styles"] = validate_widget_styles(validated["widget_styles"])
    if "ticker_speed" in validated:
        validated["ticker_speed"] = validate_ticker_speed(validated["ticker_speed"])
    for fade_key in KEYBOARD_BGM_FADE_CONFIG_KEYS:
        if fade_key in validated:
            validated[fade_key] = validate_keyboard_bgm_fade_ms(validated[fade_key], fade_key)
    if "current_ticker" in validated:
        validated["current_ticker"] = validate_current_ticker(validated["current_ticker"])
    if "ticker_presets" in validated:
        validated["ticker_presets"] = validate_ticker_presets(validated["ticker_presets"])
    if "ticker_scene_map" in validated:
        req_preset_count = (
            len(validated["ticker_presets"])
            if "ticker_presets" in validated and isinstance(validated["ticker_presets"], list)
            else None
        )
        validated["ticker_scene_map"] = validate_ticker_scene_map(
            validated["ticker_scene_map"],
            preset_count=req_preset_count,
        )
    return validated


def _normalize_loaded_obs_fields(cfg):
    """読み込んだ twitch_config.json の OBS 共通設定を安全に正規化する。"""
    port = cfg.get("obs_ws_port")
    if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
        cfg["obs_ws_port"] = OBS_WS_UPSTREAM_PORT
    for field in _OBS_NAME_CONFIG_FIELDS:
        raw_map = cfg.get(field)
        if not isinstance(raw_map, dict):
            cfg[field] = {}
            continue
        cleaned = {}
        for k, v in raw_map.items():
            if not isinstance(k, str) or not isinstance(v, str):
                continue
            if _has_control_chars(k) or _has_control_chars(v):
                continue
            nk = k.strip()
            if not nk or nk in _DISALLOWED_MAP_KEYS or len(nk) > MAX_OBS_NAME_KEY_LEN:
                continue
            nv = v.strip()
            if len(nv) > MAX_OBS_NAME_VALUE_LEN:
                continue
            cleaned[nk] = nv
            if len(cleaned) >= MAX_OBS_NAME_MAP_ENTRIES:
                break
        cfg[field] = cleaned
    raw_streamer = cfg.get("streamer_name")
    if isinstance(raw_streamer, str) and not _has_control_chars(raw_streamer):
        cfg["streamer_name"] = raw_streamer.strip()[:MAX_STREAMER_NAME_LEN]
    else:
        cfg["streamer_name"] = ""

    raw_wiz = cfg.get("wizard_completed")
    cfg["wizard_completed"] = raw_wiz if isinstance(raw_wiz, bool) else False

    merged_enabled = dict(DEFAULT_ENABLED_WIDGETS)
    raw_enabled = cfg.get("enabled_widgets")
    if isinstance(raw_enabled, dict):
        for wkey in KNOWN_WIDGET_IDS:
            if isinstance(raw_enabled.get(wkey), bool):
                merged_enabled[wkey] = raw_enabled[wkey]
    cfg["enabled_widgets"] = merged_enabled

    merged_styles = copy.deepcopy(DEFAULT_WIDGET_STYLES)
    raw_styles = cfg.get("widget_styles")
    if isinstance(raw_styles, dict):
        for wkey in WIDGET_STYLE_KEYS:
            raw_w = raw_styles.get(wkey)
            if not isinstance(raw_w, dict):
                continue
            schema = _WIDGET_STYLE_SCHEMAS[wkey]
            for k, spec in schema.items():
                if k in raw_w:
                    try:
                        merged_styles[wkey][k] = _validate_single_style_field(wkey, k, raw_w[k], spec)
                    except ValueError:
                        pass
    cfg["widget_styles"] = merged_styles

    for fade_key in KEYBOARD_BGM_FADE_CONFIG_KEYS:
        raw_fade = cfg.get(fade_key)
        if fade_key not in cfg or raw_fade is None:
            cfg[fade_key] = DEFAULT_KEYBOARD_BGM_FADE_MS
        elif (
            isinstance(raw_fade, bool)
            or not isinstance(raw_fade, int)
            or raw_fade < MIN_KEYBOARD_BGM_FADE_MS
            or raw_fade > MAX_KEYBOARD_BGM_FADE_MS
        ):
            print(
                f"Warning: invalid {fade_key} in twitch_config.json;"
                f" falling back to {DEFAULT_KEYBOARD_BGM_FADE_MS}"
            )
            cfg[fade_key] = DEFAULT_KEYBOARD_BGM_FADE_MS

    if "ticker_scene_map" in cfg:
        raw_presets = cfg.get("ticker_presets")
        loaded_preset_count = (
            len(raw_presets) if isinstance(raw_presets, list) else DEFAULT_TICKER_PRESET_COUNT
        )
        sanitized_scene_map = _sanitize_loaded_ticker_scene_map(
            cfg.get("ticker_scene_map"),
            loaded_preset_count,
        )
        if sanitized_scene_map is None:
            cfg.pop("ticker_scene_map", None)
        else:
            cfg["ticker_scene_map"] = sanitized_scene_map


def _extract_explicit_enabled_widgets(raw_cfg):
    """twitch_config.json の生辞書から明示記載された bool 値の enabled_widgets のみを抽出する。"""
    explicit = {}
    if not isinstance(raw_cfg, dict):
        return explicit
    raw_enabled = raw_cfg.get("enabled_widgets")
    if not isinstance(raw_enabled, dict):
        return explicit
    for wkey in KNOWN_WIDGET_IDS:
        val = raw_enabled.get(wkey)
        if isinstance(val, bool):
            explicit[wkey] = val
    return explicit


def _load_twitch_config_uncached_with_meta():
    with _CONFIG_LOCK:
        base = {
            "client_id": "",
            "client_secret": "",
            "access_token": "",
            "obs_password": "",
            "obs_ws_port": OBS_WS_UPSTREAM_PORT,
            "obs_scene_names": {},
            "obs_media_sources": {},
            "obs_filter_names": {},
            "obs_audio_sources": {},
            "streamer_name": "",
            "api_token": "",
            "current_ticker": "",
            "ticker_speed": 80,
            "keyboard_bgm_fade_out_ms": DEFAULT_KEYBOARD_BGM_FADE_MS,
            "keyboard_bgm_fade_in_ms": DEFAULT_KEYBOARD_BGM_FADE_MS,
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
            "enabled_widgets": dict(DEFAULT_ENABLED_WIDGETS),
            "widget_styles": copy.deepcopy(DEFAULT_WIDGET_STYLES),
            "viewer_settings": DEFAULT_COMMENT_VIEWER_SETTINGS.copy()
        }
        if not os.path.exists(CONFIG_FILE):
            return base, _make_config_status(CONFIG_STATUS_MISSING), {}
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                explicit_enabled = _extract_explicit_enabled_widgets(loaded)
                base.update(loaded)
                if "viewer_settings" in loaded and isinstance(loaded["viewer_settings"], dict):
                    merged_vs = DEFAULT_COMMENT_VIEWER_SETTINGS.copy()
                    merged_vs.update(loaded["viewer_settings"])
                    # T3/T4: hide_emote_only は厳密な bool のみ受け入れ、非 bool 破損値は安全側 False へ正規化
                    merged_vs["hide_emote_only"] = (merged_vs.get("hide_emote_only") is True)
                    base["viewer_settings"] = merged_vs
                _scrub_template_placeholders(base)
                _normalize_loaded_obs_fields(base)
                return base, _make_config_status(CONFIG_STATUS_OK), explicit_enabled
            print("Error loading twitch_config.json: root_not_object (root must be a JSON object)")
            _backup_corrupt_config_file()
            return base, _make_config_status(CONFIG_STATUS_CORRUPT, CONFIG_ERROR_ROOT_NOT_OBJECT), {}
        except FileNotFoundError:
            return base, _make_config_status(CONFIG_STATUS_MISSING), {}
        except UnicodeDecodeError:
            print("Error loading twitch_config.json: invalid_encoding")
            _backup_corrupt_config_file()
            return base, _make_config_status(CONFIG_STATUS_CORRUPT, CONFIG_ERROR_INVALID_ENCODING), {}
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
            return base, status, {}
        except Exception:
            print("Error loading twitch_config.json: read_error")
            _backup_corrupt_config_file()
            return base, _make_config_status(CONFIG_STATUS_CORRUPT, CONFIG_ERROR_READ_ERROR), {}


def _load_twitch_config_uncached_with_status():
    cfg, status, _explicit = _load_twitch_config_uncached_with_meta()
    return cfg, status


def _load_twitch_config_uncached():
    cfg, _ = _load_twitch_config_uncached_with_status()
    return cfg


# HTTP API (/api/twitch/save-config) からクライアントが保存できる設定キーのホワイトリスト (Issue #49 / #153)。
# obs_ws_host / api_token 等は HTTP API 経由で変更させない。
CLIENT_WRITABLE_CONFIG_KEYS = frozenset({
    "client_id",
    "client_secret",
    "access_token",
    "refresh_token",
    "broadcaster_id",
    "channel_name",
    "obs_password",
    "obs_ws_port",
    "obs_scene_names",
    "obs_media_sources",
    "obs_filter_names",
    "obs_audio_sources",
    "streamer_name",
    "current_ticker",
    "ticker_speed",
    "keyboard_bgm_fade_out_ms",
    "keyboard_bgm_fade_in_ms",
    "ticker_presets",
    "ticker_scene_map",
    "title_templates",
    "category_presets",
    "x_share_prefix",
    "youtube_handle",
    "youtube_video_id",
    "twitcasting_client_id",
    "twitcasting_client_secret",
    "twitcasting_user_id",
    "pngtuber_source_name",
    "wizard_completed",
    "enabled_widgets",
    "widget_styles",
    "viewer_settings",
})


def save_twitch_config(
    data,
    allow_empty_keys=(),
    allow_api_token=False,
    allowed_keys=None,
    raise_on_error=False,
):
    if not isinstance(data, dict):
        return load_twitch_config()

    allowed_set = frozenset(allowed_keys) if allowed_keys is not None else None

    with _CONFIG_LOCK:
        _ensure_config_loaded_locked()
        if _CONFIG_CACHE["status"].get("status") == CONFIG_STATUS_CORRUPT:
            raise ConfigCorruptError("twitch_config.json is corrupt; save aborted")
        current = copy.deepcopy(_CONFIG_CACHE["value"])
        explicit_enabled = dict(_CONFIG_CACHE.get("explicit_enabled_widgets") or {})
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
            if "hide_emote_only" in sanitized["viewer_settings"]:
                if not isinstance(sanitized["viewer_settings"]["hide_emote_only"], bool):
                    raise ValueError(
                        "viewer_settings.hide_emote_only は真偽値 (true / false) で指定してください"
                    )
            vs = current.get("viewer_settings", DEFAULT_COMMENT_VIEWER_SETTINGS.copy()).copy()
            vs.update(sanitized["viewer_settings"])
            sanitized["viewer_settings"] = vs

        if "enabled_widgets" in sanitized and isinstance(sanitized["enabled_widgets"], dict):
            for wkey in KNOWN_WIDGET_IDS:
                if wkey in sanitized["enabled_widgets"] and isinstance(sanitized["enabled_widgets"][wkey], bool):
                    explicit_enabled[wkey] = sanitized["enabled_widgets"][wkey]
            ew = dict(DEFAULT_ENABLED_WIDGETS)
            if isinstance(current.get("enabled_widgets"), dict):
                ew.update(current["enabled_widgets"])
            ew.update(sanitized["enabled_widgets"])
            sanitized["enabled_widgets"] = ew

        if "widget_styles" in sanitized and isinstance(sanitized["widget_styles"], dict):
            ws = copy.deepcopy(DEFAULT_WIDGET_STYLES)
            if isinstance(current.get("widget_styles"), dict):
                for wkey in WIDGET_STYLE_KEYS:
                    if isinstance(current["widget_styles"].get(wkey), dict):
                        ws[wkey].update(current["widget_styles"][wkey])
            for wkey, wval in sanitized["widget_styles"].items():
                if wkey in ws and isinstance(wval, dict):
                    ws[wkey].update(wval)
            sanitized["widget_styles"] = ws

        # _OBS_NAME_CONFIG_FIELDS 全4フィールドを _CONFIG_LOCK 下でキー単位マージし、
        # 部分保存時に未指定キー (Private 固有キー等) を保全する (Issue #187, #199, T2)。
        for field in _OBS_NAME_CONFIG_FIELDS:
            if field in sanitized and isinstance(sanitized[field], dict):
                merged_map = (
                    dict(current.get(field))
                    if isinstance(current.get(field), dict)
                    else {}
                )
                merged_map.update(sanitized[field])
                if len(merged_map) > MAX_OBS_NAME_MAP_ENTRIES:
                    raise ValueError(f"{field} は最大 {MAX_OBS_NAME_MAP_ENTRIES} 件までです")
                if field == "obs_scene_names":
                    validate_public_obs_scene_names_unique(merged_map)
                sanitized[field] = merged_map

        if "ticker_presets" in sanitized and isinstance(sanitized["ticker_presets"], list):
            effective_preset_count = len(sanitized["ticker_presets"])
        elif isinstance(current.get("ticker_presets"), list):
            effective_preset_count = len(current["ticker_presets"])
        else:
            effective_preset_count = DEFAULT_TICKER_PRESET_COUNT

        if "ticker_scene_map" in sanitized:
            if sanitized["ticker_scene_map"] is None:
                sanitized.pop("ticker_scene_map", None)
                current.pop("ticker_scene_map", None)
            else:
                sanitized["ticker_scene_map"] = validate_ticker_scene_map(
                    sanitized["ticker_scene_map"],
                    preset_count=effective_preset_count,
                )
        elif "ticker_presets" in sanitized and isinstance(current.get("ticker_scene_map"), dict):
            # Private Controller 等の ticker_presets 単独保存 (4件切り詰め等) で
            # 範囲外となった既存 ticker_scene_map インデックスを 400 にせず None クランプする (Issue #187)。
            sanitized["ticker_scene_map"] = _clamp_ticker_scene_map_to_preset_count(
                current["ticker_scene_map"],
                effective_preset_count,
            )

        current.update(sanitized)

        # enabled_widgets を明示保存していない状態で他設定（api_token / obs_password 等）を
        # 保存しても、DEFAULT_ENABLED_WIDGETS が明示設定としてディスクに固定化されないようにする (Issue #181)。
        to_write = copy.deepcopy(current)
        if explicit_enabled:
            to_write["enabled_widgets"] = dict(explicit_enabled)
        else:
            to_write.pop("enabled_widgets", None)

        parent_dir = os.path.dirname(os.path.abspath(CONFIG_FILE))
        tmp_file = f"{CONFIG_FILE}.tmp.{threading.get_ident()}"
        try:
            os.makedirs(parent_dir, exist_ok=True)
            with open(tmp_file, "w", encoding="utf-8") as f:
                json.dump(to_write, f, indent=2, ensure_ascii=False)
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
            if raise_on_error:
                raise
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
        if ch.isdigit():
            j = i + 1
            while j < n and text[j].isdigit():
                j += 1
            tokens.append(("NUM", text[i:j]))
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
            except (OSError, UnicodeDecodeError) as exc:
                print(
                    f"[env-local] env-config.local.js の読み取りに失敗したため空値として扱います ({type(exc).__name__})",
                    file=sys.stderr,
                )
                parsed = _empty_obs_names()
        cache_dict["key"] = key
        cache_dict["value"] = parsed
        return copy.deepcopy(parsed)


def _parse_env_local_settings_from_js(text):
    """shared/env-config.local.js から移行対象の OBS 共通設定一式を抽出する (Issue #153)。"""
    out = _parse_obs_names_from_js(text)
    out["obs_password"] = ""
    out["obs_ws_port"] = None
    out["streamer_name"] = ""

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
        if brace_depth == 1 and tok[0] in ("IDENT", "STR") and i + 2 < n and tokens[i + 1] == ("PUNCT", ":"):
            val_tok = tokens[i + 2]
            if tok[1] == "OBS_DEFAULT_PASSWORD" and val_tok[0] == "STR":
                pw = val_tok[1]
                if pw and pw != "YOUR_OBS_PASSWORD" and not _has_control_chars(pw):
                    out["obs_password"] = pw[:MAX_OBS_PASSWORD_LEN]
                i += 3
                continue
            if tok[1] == "STREAMER_NAME" and val_tok[0] == "STR":
                sname = val_tok[1].strip()
                if sname and sname != "STREAMER_NAME" and not _has_control_chars(sname):
                    out["streamer_name"] = sname[:MAX_STREAMER_NAME_LEN]
                i += 3
                continue
            if tok[1] == "OBS_DEFAULT_PORT" and val_tok[0] in ("NUM", "STR"):
                raw_port = val_tok[1].strip()
                if raw_port.isascii() and raw_port.isdigit():
                    port_val = int(raw_port)
                    if 1 <= port_val <= 65535:
                        out["obs_ws_port"] = port_val
                i += 3
                continue
        i += 1
    return out


def migrate_env_local_to_config(env_file=None):
    """shared/env-config.local.js の OBS 共通設定を data/twitch_config.json へ初回移行する (Issue #153)。

    - twitch_config.json 側の既存設定は上書きせず、未設定項目のみ取り込む。
    - twitch_config.json が破損している場合 (corrupt) は保存・リネームを行わず元の内容を保護する。
    - 移行（または取り込み不要の確認）完了後、env-config.local.js を `.migrated` へリネームして併存を解消する。

    戻り値: "migrated" | "deduplicated" | "noop" | "skipped_corrupt" | "error"
    """
    path = ENV_LOCAL_JS_FILE if env_file is None else env_file
    if not path or not os.path.isfile(path):
        return "noop"
    with _MIGRATION_LOCK:
        if not os.path.isfile(path):
            return "noop"
        with _CONFIG_LOCK:
            _ensure_config_loaded_locked()
            status = _CONFIG_CACHE["status"].get("status")
            if status == CONFIG_STATUS_CORRUPT:
                print(
                    "[data-migration] twitch_config.json が破損しているため env-config.local.js の移行を保留します",
                    file=sys.stderr,
                )
                return "skipped_corrupt"
            current = copy.deepcopy(_CONFIG_CACHE["value"])
            try:
                with open(path, "r", encoding="utf-8") as f:
                    text = f.read()
                parsed = _parse_env_local_settings_from_js(text)
            except Exception as exc:
                print(
                    f"[data-migration] env-config.local.js の読み込みに失敗したため保持します ({type(exc).__name__})",
                    file=sys.stderr,
                )
                return "error"

            updates = {}
            if not current.get("obs_password") and parsed.get("obs_password"):
                updates["obs_password"] = parsed["obs_password"]
            if (
                current.get("obs_ws_port", OBS_WS_UPSTREAM_PORT) == OBS_WS_UPSTREAM_PORT
                and parsed.get("obs_ws_port") is not None
                and parsed["obs_ws_port"] != OBS_WS_UPSTREAM_PORT
            ):
                updates["obs_ws_port"] = parsed["obs_ws_port"]
            if not current.get("streamer_name") and parsed.get("streamer_name"):
                updates["streamer_name"] = parsed["streamer_name"]
            if not current.get("pngtuber_source_name") and parsed.get("pngtuber_source_name"):
                updates["pngtuber_source_name"] = parsed["pngtuber_source_name"]
            for field in _OBS_NAME_CONFIG_FIELDS:
                parsed_map = parsed.get(field) or {}
                if parsed_map:
                    existing_map = current.get(field) if isinstance(current.get(field), dict) else {}
                    merged_map = dict(parsed_map)
                    merged_map.update(existing_map)
                    try:
                        validated_map = validate_obs_name_map(merged_map, field)
                    except ValueError as exc:
                        print(
                            f"[data-migration] env-config.local.js の {field} が検証エラーのため"
                            f"移行を中断し元ファイルを保持します ({exc})",
                            file=sys.stderr,
                        )
                        return "error"
                    if validated_map != existing_map:
                        updates[field] = validated_map

            if updates:
                try:
                    save_twitch_config(
                        updates,
                        allowed_keys=CLIENT_WRITABLE_CONFIG_KEYS,
                        raise_on_error=True,
                    )
                except Exception as exc:
                    print(
                        f"[data-migration] env-config.local.js からの設定保存に失敗したため元ファイルを保持します"
                        f" ({type(exc).__name__})",
                        file=sys.stderr,
                    )
                    return "error"

            backup_path = _make_migrated_backup_path(path)
            try:
                os.replace(path, backup_path)
                if updates:
                    print(
                        f"[data-migration] env-config.local.js を twitch_config.json へ移行しました: "
                        f"{os.path.basename(path)} -> {os.path.basename(backup_path)}"
                    )
                    return "migrated"
                print(
                    f"[data-migration] env-config.local.js を退避しました (twitch_config.json を正本として維持): "
                    f"{os.path.basename(path)} -> {os.path.basename(backup_path)}"
                )
                return "deduplicated"
            except OSError as exc:
                print(
                    f"[data-migration] env-config.local.js の退避に失敗しました ({type(exc).__name__})",
                    file=sys.stderr,
                )
                return "error"


_PNGTUBER_IMAGE_EXTENSIONS = frozenset({
    ".png",
    ".apng",
    ".webp",
    ".gif",
    ".jpg",
    ".jpeg",
    ".avif",
})


def _is_non_empty_setting(value):
    """空文字・空白のみ・テンプレートプレースホルダ (YOUR_...) を除外して実値有無を判定する。"""
    if not isinstance(value, str):
        return False
    stripped = value.strip()
    if not stripped or stripped.startswith("YOUR_"):
        return False
    return True


def _is_valid_json_object_file(path, label):
    """補助設定ファイルが存在し有効な JSON オブジェクトとして読めるかを読み取り専用で検査する (T4)。"""
    if not path or not os.path.isfile(path):
        return False
    try:
        with open(path, "r", encoding="utf-8") as f:
            parsed = json.load(f)
        if not isinstance(parsed, dict):
            print(f"[wizard-detect] {label} のルートが JSON オブジェクトではないため未設定扱いとします", file=sys.stderr)
            return False
        return True
    except UnicodeDecodeError:
        print(f"[wizard-detect] {label} が UTF-8 で読めないため未設定扱いとします", file=sys.stderr)
        return False
    except json.JSONDecodeError:
        print(f"[wizard-detect] {label} の JSON 構文が不正なため未設定扱いとします", file=sys.stderr)
        return False
    except OSError as exc:
        print(f"[wizard-detect] {label} の読み込みに失敗したため未設定扱いとします ({type(exc).__name__})", file=sys.stderr)
        return False


def _has_comment_viewer_users_file(path):
    """comment_viewer_users.json に 1 件以上のユーザー記録があるかを読み取り専用で検査する (T4)。"""
    if not path or not os.path.isfile(path):
        return False
    try:
        with open(path, "r", encoding="utf-8") as f:
            parsed = json.load(f)
        if not isinstance(parsed, dict):
            print("[wizard-detect] comment_viewer_users.json のルートが JSON オブジェクトではないため未設定扱いとします", file=sys.stderr)
            return False
        return any(isinstance(k, str) and isinstance(v, dict) for k, v in parsed.items())
    except (UnicodeDecodeError, json.JSONDecodeError, OSError) as exc:
        print(
            f"[wizard-detect] comment_viewer_users.json の読み込みに失敗したため未設定扱いとします ({type(exc).__name__})",
            file=sys.stderr,
        )
        return False


def _has_pngtuber_custom_images(dir_path):
    """pngtuber_images ディレクトリ配下に有効な画像ファイルが存在するかを読み取り専用で検査する (T4)。"""
    if not dir_path or not os.path.isdir(dir_path):
        return False
    try:
        for _root, dirs, files in os.walk(dir_path):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for name in files:
                if name.startswith("."):
                    continue
                _, ext = os.path.splitext(name)
                if ext.lower() in _PNGTUBER_IMAGE_EXTENSIONS:
                    return True
        return False
    except OSError as exc:
        print(
            f"[wizard-detect] pngtuber_images の走査に失敗したため未設定扱いとします ({type(exc).__name__})",
            file=sys.stderr,
        )
        return False


def _setting_value_modified(val, default_val):
    """default_val と期待型が一致し、かつ値が既定値と異なる場合のみ True を返す (T3)。"""
    if isinstance(default_val, bool):
        return isinstance(val, bool) and val != default_val
    if isinstance(default_val, (int, float)):
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            return False
        if not math.isfinite(val):
            return False
        return val != default_val
    if isinstance(default_val, str):
        return isinstance(val, str) and val != default_val
    return type(val) is type(default_val) and val != default_val


def _viewer_settings_modified(viewer_settings):
    if not isinstance(viewer_settings, dict):
        return False
    for key, default_val in DEFAULT_COMMENT_VIEWER_SETTINGS.items():
        if key not in viewer_settings:
            continue
        if _setting_value_modified(viewer_settings[key], default_val):
            return True
    return False


def _widget_style_modified(widget_styles, wkey):
    if not isinstance(widget_styles, dict):
        return False
    current = widget_styles.get(wkey)
    default = DEFAULT_WIDGET_STYLES.get(wkey)
    if not isinstance(current, dict) or not isinstance(default, dict):
        return False
    for key, default_val in default.items():
        if key not in current:
            continue
        if _setting_value_modified(current[key], default_val):
            return True
    return False


def _resolve_widget_detect_dirs(data_dir=None, base_dir=None):
    """補助設定ファイル探索用の data_dir / legacy base_dir を解決する。

    テスト等で CONFIG_FILE がデフォルト以外へ差し替えられている場合は、
    CONFIG_FILE の親ディレクトリを data_dir とし、リポジトリ直下の旧ファイル誤検出を防ぐ。
    """
    if data_dir is not None:
        resolved_data = data_dir
    elif CONFIG_FILE != _DEFAULT_CONFIG_FILE:
        resolved_data = os.path.dirname(os.path.abspath(CONFIG_FILE))
    else:
        resolved_data = DATA_DIR

    if base_dir is not None:
        resolved_base = base_dir
    elif CONFIG_FILE == _DEFAULT_CONFIG_FILE and data_dir is None:
        resolved_base = BASE_DIR
    else:
        resolved_base = None
    return resolved_data, resolved_base


def detect_configured_widgets(
    config=None,
    *,
    explicit_enabled_widgets=None,
    data_dir=None,
    base_dir=None,
):
    """全 9 機能について、現在構成から観測可能な「設定済み」状態を読み取り専用で判定する (Issue #181)。

    - 補助設定ファイル検査は読み取り専用とし、未存在時のファイル作成や自動移行を行わない (T4)。
    - pngtuber_config.example.json フォールバックは設定済みと誤認しない (T4)。
    - screen_share_annotate / midi_keyboard / end_roll はサーバー側専用設定ファイルを持たないため、
      明示的な enabled_widgets[id] === True のみで判定する (T9)。
    - stamp_alert は Twitch 認証のみでは comment_viewer と区別不能なため、
      widget_styles.stamp_alert の変更のみで判定する (T9)。
    """
    cfg = load_twitch_config() if config is None else (config if isinstance(config, dict) else {})
    if explicit_enabled_widgets is None:
        explicit = get_explicit_enabled_widgets() if config is None else {}
    elif isinstance(explicit_enabled_widgets, dict):
        explicit = explicit_enabled_widgets
    else:
        explicit = {}

    resolved_data, resolved_base = _resolve_widget_detect_dirs(data_dir=data_dir, base_dir=base_dir)

    def _candidate_paths(filename):
        paths = [os.path.join(resolved_data, filename)]
        if resolved_base is not None:
            legacy = os.path.join(resolved_base, filename)
            if not _same_path(legacy, paths[0]):
                paths.append(legacy)
        return paths

    # 1. comment_viewer
    yt_handle = cfg.get("youtube_handle")
    has_yt_handle = _is_non_empty_setting(yt_handle) and str(yt_handle).strip().lower() != "@your_channel"
    comment_viewer_configured = (
        (_is_non_empty_setting(cfg.get("client_id")) and _is_non_empty_setting(cfg.get("access_token")))
        or _is_non_empty_setting(cfg.get("channel_name"))
        or has_yt_handle
        or (
            _is_non_empty_setting(cfg.get("twitcasting_access_token"))
            and _is_non_empty_setting(cfg.get("twitcasting_user_id"))
        )
        or _viewer_settings_modified(cfg.get("viewer_settings"))
        or _widget_style_modified(cfg.get("widget_styles"), "comment_viewer")
        or any(_has_comment_viewer_users_file(p) for p in _candidate_paths("comment_viewer_users.json"))
    )

    # 2. png_avatar (pngtuber_config.example.json は参照しない)
    env_pngtuber_src = ""
    if resolved_base is not None:
        env_local_path = os.path.join(resolved_base, "shared", "env-config.local.js")
        env_obs_names = read_env_local_obs_names(env_file=env_local_path)
        if isinstance(env_obs_names, dict):
            env_pngtuber_src = env_obs_names.get("pngtuber_source_name")
    png_img_dirs = [os.path.join(resolved_data, "pngtuber_images")]
    if resolved_base is not None:
        legacy_img_dir = os.path.join(resolved_base, "PngTuber", "images")
        if not _same_path(legacy_img_dir, png_img_dirs[0]):
            png_img_dirs.append(legacy_img_dir)
    png_avatar_configured = (
        any(_is_valid_json_object_file(p, "pngtuber_config.json") for p in _candidate_paths("pngtuber_config.json"))
        or _is_non_empty_setting(cfg.get("pngtuber_source_name"))
        or _is_non_empty_setting(env_pngtuber_src)
        or any(_has_pngtuber_custom_images(d) for d in png_img_dirs)
    )

    # 3. voice_command
    voice_command_configured = any(
        _is_valid_json_object_file(p, "voice_command_config.json")
        for p in _candidate_paths("voice_command_config.json")
    )

    # 4. clock
    clock_configured = _widget_style_modified(cfg.get("widget_styles"), "clock")

    # 5. ticker
    raw_speed = cfg.get("ticker_speed")
    ticker_speed_modified = (
        not isinstance(raw_speed, bool)
        and isinstance(raw_speed, (int, float))
        and raw_speed != 80
    )
    raw_presets = cfg.get("ticker_presets")
    has_ticker_scene_map = isinstance(cfg.get("ticker_scene_map"), dict)
    ticker_configured = (
        _is_non_empty_setting(cfg.get("current_ticker"))
        or (isinstance(raw_presets, list) and len(raw_presets) > 0)
        or ticker_speed_modified
        or has_ticker_scene_map
        or _widget_style_modified(cfg.get("widget_styles"), "ticker")
    )

    # 6. stamp_alert (T9: Twitch 認証のみでは comment_viewer と区別できないため style 変更のみ)
    stamp_alert_configured = _widget_style_modified(cfg.get("widget_styles"), "stamp_alert")

    # 7-9. screen_share_annotate / midi_keyboard / end_roll (T9: 明示 enabled_widgets のみ)
    return {
        "comment_viewer": bool(comment_viewer_configured),
        "png_avatar": bool(png_avatar_configured),
        "voice_command": bool(voice_command_configured),
        "screen_share_annotate": explicit.get("screen_share_annotate") is True,
        "clock": bool(clock_configured),
        "ticker": bool(ticker_configured),
        "stamp_alert": bool(stamp_alert_configured),
        "midi_keyboard": explicit.get("midi_keyboard") is True,
        "end_roll": explicit.get("end_roll") is True,
    }


def resolve_wizard_initial_enabled(configured_widgets, explicit_enabled_widgets=None):
    """ウィザード Step 1 の初期チェック状態を解決する (Issue #181)。

    優先順位:
    1. twitch_config.json に明示保存された enabled_widgets の真偽値 (bool) を正本とする。
    2. 未記載のキーは configured_widgets（実構成の観測結果）を反映する（未設定は False）。
    """
    explicit = explicit_enabled_widgets if isinstance(explicit_enabled_widgets, dict) else {}
    configured = configured_widgets if isinstance(configured_widgets, dict) else {}
    resolved = {}
    for wid in KNOWN_WIDGET_IDS:
        val = explicit.get(wid)
        if isinstance(val, bool):
            resolved[wid] = val
        else:
            resolved[wid] = bool(configured.get(wid, False))
    return resolved


# 注: server.config の import だけで旧ファイル移行が発火しないよう、
# カテゴリプリセットの上書き適用 (_apply_category_preset_overrides) は
# サーバー起動処理 (server.py の run()) から明示的に呼び出す。

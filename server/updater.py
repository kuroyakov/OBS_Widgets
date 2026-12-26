"""自己アップデーター コアモジュール (Issue #231 Phase 2 / Issue #232 Phase 3)。

設計不変条件:
- 固定信頼起点: GitHub リポジトリ (`kuroyakov/OBS_Widgets`) および固定ホスト Allowlist
  (`api.github.com` / `github.com` / `objects.githubusercontent.com` /
  `release-assets.githubusercontent.com`) の HTTPS のみ許可し、リダイレクト全段を検証する。
- 任意 URL・HTTP ダウングレード・認証情報付き URL・ダウングレード版／同一版適用を拒否する。
- 第 1 層（Ed25519 署名検証）: `PINNED_RELEASE_PUBLIC_KEYS` 設定時は `SHA256SUMS.txt` のパースおよび
  ZIP ダウンロードより前に `SHA256SUMS.txt.sig` を標準ライブラリのみの RFC 8032 検証器
  (`server/ed25519.py`) で fail-closed 検証する（複数鍵ローテーション対応）。
- 第 2 層（SHA-256 検証）: 認証済み `SHA256SUMS.txt` と配布 ZIP を `hmac.compare_digest` で
  全バイト照合し、不一致時は `.part` を即削除して中止する。
- `updater/` および `backups/` は `<BASE_DIR>` および `<DATA_DIR>` の外に配置し、
  バックアップは上限 2 世代（`state.json` 参照中・ロールバック保護分を除外）で自動掃除する。
- `.git`（ディレクトリまたは submodule ファイル）存在時および配布パッケージマーカー不在時は
  自己更新を無効化する (Phase 1 `resolve_install_mode` と整合)。
"""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import AbstractSet, Any, Callable, Mapping, Sequence

from . import config as server_config
from . import ed25519 as server_ed25519
from . import version as server_version

# ---------------------------------------------------------------------------
# 固定信頼起点・上限・定数
# ---------------------------------------------------------------------------

GITHUB_REPO_OWNER = "kuroyakov"
GITHUB_REPO_NAME = "OBS_Widgets"
GITHUB_RELEASES_API_PATH = f"/repos/{GITHUB_REPO_OWNER}/{GITHUB_REPO_NAME}/releases"
GITHUB_RELEASES_API_URL = f"https://api.github.com{GITHUB_RELEASES_API_PATH}?per_page=20"
GITHUB_RELEASE_DOWNLOAD_PREFIX = f"/{GITHUB_REPO_OWNER}/{GITHUB_REPO_NAME}/releases/download/"

ALLOWED_API_HOSTS: frozenset[str] = frozenset({"api.github.com"})
ALLOWED_DOWNLOAD_HOSTS: frozenset[str] = frozenset(
    {
        "github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
    }
)

MAX_REDIRECTS = 5
HTTP_TIMEOUT_SEC = 20.0
DOWNLOAD_TIMEOUT_SEC = 60.0
MAX_API_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_CHECKSUMS_BYTES = 64 * 1024
MAX_SIGNATURE_BYTES = 8 * 1024
MAX_SIGNATURE_LINES = 8
MAX_ARCHIVE_BYTES = 250 * 1024 * 1024
MAX_EXTRACTED_FILES = 6000
MAX_EXTRACTED_BYTES = 600 * 1024 * 1024
DISK_SPACE_MARGIN_BYTES = 100 * 1024 * 1024
MAX_BACKUP_GENERATIONS = 2

OBS_WIDGETS_ARCHIVE_ROOT = "obs-widgets"
CHECKSUMS_ASSET_NAME = "SHA256SUMS.txt"
CHECKSUMS_SIG_ASSET_NAME = "SHA256SUMS.txt.sig"
SIGNATURE_SCHEME_PREFIX = "ed25519"

# リリース署名検証用のピン留め Ed25519 公開鍵セット（Phase 3 / Issue #232）。
# 形式: {key_id: standard_base64(raw_32B_ed25519_public_key)}
# オーナー作業（docs/RELEASE_KEY_RUNBOOK.md 参照）:
#   1. ローカルで `python3 tools/sign_release.py keygen --key-id 2026-primary` を実行
#   2. 出力された公開鍵（32B raw Base64）のみをここへ登録してコミットする
#      （秘密鍵は GitHub Environment `release` の Secrets のみに登録し、リポジトリへは絶対に含めない）
#   3. 計画的ローテーション移行期は新旧 2 鍵を併記できる
# 例:
# PINNED_RELEASE_PUBLIC_KEYS: dict[str, str] = {
#     "2026-primary": "<32-byte raw Ed25519 public key in standard Base64>",
# }
PINNED_RELEASE_PUBLIC_KEYS: dict[str, str] = {}

SIGNATURE_RECOVERY_GUIDANCE = (
    "公式 GitHub Releases（https://github.com/kuroyakov/OBS_Widgets/releases）を確認のうえ、"
    "最新版 ZIP を手動ダウンロードして上書き展開することで安全に復旧できます"
    "（設定・認証情報・ログなどの data/ は外部領域に保持されます）。"
)

STATE_FILENAME = "state.json"
LOCK_FILENAME = "update.lock"
BACKUP_META_FILENAME = "backup_meta.json"

FORBIDDEN_URL_INPUT_KEYS: frozenset[str] = frozenset(
    {
        "url",
        "download_url",
        "asset_url",
        "checksums_url",
        "signature_url",
        "api_url",
        "repo",
        "repository",
        "source_url",
    }
)

PROTECTED_NEVER_TOUCH_ENTRIES: frozenset[str] = frozenset({"data", ".git", "extensions"})

KNOWN_MANAGED_TOP_ENTRIES: frozenset[str] = frozenset(
    {
        "Admin",
        "ChatCanvas",
        "Clock",
        "CommentViewer",
        "EndRoll",
        "KeyboardVisualizer",
        "PngTuber",
        "StampAlert_Twitch",
        "Ticker",
        "VoiceCommand",
        "WebCanvas",
        "jimakuChan-auto-lang",
        "shared",
        "docs",
        "server",
        "python",
        "__pycache__",
        "README.md",
        "PRIVACY.md",
        "SECURITY.md",
        "LICENSE",
        "obs_widgets_launcher.lua",
        "server.py",
        server_version.PACKAGE_MARKER_FILENAME,
        "pngtuber_config.example.json",
        "twitch_config.example.json",
        "voice_command_config.example.json",
    }
)

REQUIRED_COMMON_FILES = (
    "server.py",
    "obs_widgets_launcher.lua",
    server_version.PACKAGE_MARKER_FILENAME,
    "server/config.py",
    "server/handler.py",
    "server/version.py",
)
REQUIRED_WIN_PYTHON_FILES = ("python/pythonw.exe", "python/python.exe")

ENDROLL_RECOPY_NOTICE = (
    "統合版同梱の EndRoll/ をわんコメ（OneComme）で利用している場合は、"
    "更新後の EndRoll/ フォルダをわんコメのテンプレートフォルダ"
    "（例: templates/custom/EndRoll/）へ再コピーしてください。"
)
LAUNCHER_RELOAD_NOTICE = (
    "obs_widgets_launcher.lua が更新されました。"
    "変更は次回の OBS Studio 再起動（またはスクリプト再読み込み）で反映されます。"
)

_TAG_RE = re.compile(r"^obs-widgets-v([0-9]+\.[0-9]+\.[0-9]+)$")
_SHA256_LINE_RE = re.compile(r"^([0-9a-fA-F]{64})\s+[* ]?(.+)$")
_KEY_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SIG_LINE_RE = re.compile(r"^ed25519:([A-Za-z0-9][A-Za-z0-9._-]{0,63}):([A-Za-z0-9+/]+={0,2})$")
_SAFE_BACKUP_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:")

_UPDATER_LOCK = threading.RLock()
_STATE_CORRUPT_NOTICES: dict[str, dict[str, str]] = {}
_PREPARING_PROGRESS: dict[str, dict[str, Any]] = {}
RELEASE_CHECK_CACHE_TTL_SEC = 120.0
_RELEASE_CHECK_CACHE: dict[tuple[str, str, str], tuple[float, dict[str, Any]]] = {}


# ---------------------------------------------------------------------------
# エラー分類 (T6: 一時エラーと恒久エラーを分離)
# ---------------------------------------------------------------------------


class UpdaterError(Exception):
    """自己アップデーターの分類済みエラー基底クラス。"""

    status_code = 500
    code = "updater_error"
    transient = False
    category = "internal"

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: str | None = None,
        transient: bool | None = None,
        category: str | None = None,
    ) -> None:
        super().__init__(message)
        if status_code is not None:
            self.status_code = status_code
        if code is not None:
            self.code = code
        if transient is not None:
            self.transient = transient
        if category is not None:
            self.category = category

    def to_dict(self) -> dict[str, Any]:
        return {
            "error": str(self),
            "code": self.code,
            "transient": bool(self.transient),
            "error_category": self.category,
        }


class UpdaterDisabledError(UpdaterError):
    status_code = 409
    code = "self_update_disabled"
    transient = False
    category = "disabled"


class UpdaterBusyError(UpdaterError):
    status_code = 409
    code = "update_in_progress"
    transient = True
    category = "busy"


class UpdaterInputError(UpdaterError):
    status_code = 400
    code = "invalid_input"
    transient = False
    category = "validation"


class UpdaterVersionConflictError(UpdaterError):
    status_code = 409
    code = "downgrade_or_same_version_rejected"
    transient = False
    category = "version_conflict"


class UpdaterSecurityError(UpdaterError):
    status_code = 422
    code = "security_violation"
    transient = False
    category = "security"


class UpdaterVerificationError(UpdaterError):
    status_code = 422
    code = "verification_failed"
    transient = False
    category = "verification"


class UpdaterDiskSpaceError(UpdaterError):
    status_code = 507
    code = "insufficient_disk_space"
    transient = False
    category = "disk_space"


class UpdaterNetworkError(UpdaterError):
    status_code = 502
    code = "network_error"
    transient = True
    category = "network"


class UpdaterNotFoundError(UpdaterError):
    status_code = 404
    code = "not_found"
    transient = False
    category = "not_found"


# ---------------------------------------------------------------------------
# ユーティリティ
# ---------------------------------------------------------------------------


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _timestamp_slug() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _has_control_chars(text: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text)


def _norm_abs(path: str | os.PathLike[str]) -> str:
    return os.path.normpath(os.path.abspath(os.fspath(path)))


def _is_within_dir(candidate: str, parent: str) -> bool:
    try:
        c_real = os.path.normcase(os.path.realpath(candidate))
        p_real = os.path.normcase(os.path.realpath(parent))
        return os.path.commonpath([c_real, p_real]) == p_real
    except (OSError, ValueError):
        c_abs = os.path.normcase(os.path.abspath(candidate))
        p_abs = os.path.normcase(os.path.abspath(parent))
        try:
            return os.path.commonpath([c_abs, p_abs]) == p_abs
        except ValueError:
            return False


def _atomic_write_json(path: str, payload: dict[str, Any], *, mode: int = 0o600) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".updater.tmp.", suffix=".json", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        try:
            os.chmod(tmp_path, mode)
        except OSError:
            pass
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _is_process_alive_best_effort(pid: object) -> bool:
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            handle = kernel32.OpenProcess(0x1000, False, pid)
            if not handle:
                return ctypes.get_last_error() == 5
            try:
                exit_code = ctypes.c_uint32(0)
                ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
                if not ok:
                    return ctypes.get_last_error() == 5
                return exit_code.value == 259
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _remove_tree_safe(path: str) -> None:
    if not path or not os.path.lexists(path):
        return
    if os.path.islink(path) or os.path.isfile(path):
        os.unlink(path)
    else:
        shutil.rmtree(path)


# ---------------------------------------------------------------------------
# Semver 検証・比較 (T3)
# ---------------------------------------------------------------------------


def parse_semver(value: object) -> tuple[int, int, int]:
    """厳格な ASCII `X.Y.Z` 文字列を `(major, minor, patch)` へ変換する。"""
    if not server_version.is_valid_semver(value):
        raise UpdaterInputError(
            f"バージョン形式が不正です（ASCII X.Y.Z が必須）: {value!r}",
            code="invalid_version",
        )
    parts = str(value).split(".")
    return (int(parts[0]), int(parts[1]), int(parts[2]))


def compare_semver(a: str, b: str) -> int:
    """`a` と `b` の semver を比較して `-1` / `0` / `1` を返す。"""
    pa = parse_semver(a)
    pb = parse_semver(b)
    if pa < pb:
        return -1
    if pa > pb:
        return 1
    return 0


def ensure_upgrade_allowed(current_version: str, target_version: str) -> None:
    """厳格な昇順更新 (`target > current`) のみ許可し、ダウングレード・同一版を拒否する。"""
    if compare_semver(target_version, current_version) <= 0:
        raise UpdaterVersionConflictError(
            f"ダウングレードおよび同一バージョンの再適用は許可されていません "
            f"(現行: v{current_version}, 指定: v{target_version})。"
            "旧版へ戻す場合はローカルバックアップからのロールバックを使用してください。",
        )


def validate_no_arbitrary_url_keys(payload: dict[str, Any]) -> None:
    """クライアントから任意 URL・別リポジトリ指定が渡されたら即拒否する。"""
    for key in payload:
        if str(key).strip().lower() in FORBIDDEN_URL_INPUT_KEYS:
            raise UpdaterInputError(
                f"更新元 URL やリポジトリの任意指定 ({key}) は許可されていません。",
                code="arbitrary_url_forbidden",
            )


def get_self_update_policy(base_dir: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """Phase 1 のパッケージマーカー／.git 判定と整合した自己更新可否情報を返す。"""
    root = server_config.BASE_DIR if base_dir is None else os.fspath(base_dir)
    install_mode = server_version.resolve_install_mode(root)
    supported = install_mode == "package"
    if supported:
        reason = ""
        message = ""
    elif install_mode == "dev":
        reason = "dev_git_worktree"
        message = "開発環境（.git 存在）のため自己更新は無効化されています。"
    else:
        reason = "not_packaged_build"
        message = "配布パッケージ以外の実行環境のため自己更新は無効化されています。"
    return {
        "install_mode": install_mode,
        "self_update_supported": supported,
        "self_update_disabled_reason": reason,
        "disabled_message": message,
        "current_version": server_version.resolve_app_version(root),
    }


def ensure_self_update_enabled(base_dir: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    policy = get_self_update_policy(base_dir)
    if not policy["self_update_supported"]:
        raise UpdaterDisabledError(
            policy["disabled_message"],
            code=policy["self_update_disabled_reason"] or "self_update_disabled",
        )
    return policy


# ---------------------------------------------------------------------------
# ディレクトリ解決（<BASE_DIR> および <DATA_DIR> の外を保証）
# ---------------------------------------------------------------------------


def resolve_updater_dirs(
    base_dir: str | os.PathLike[str] | None = None,
    data_dir: str | os.PathLike[str] | None = None,
    environ: dict[str, str] | os._Environ[str] | None = None,
    *,
    platform: str | None = None,
) -> dict[str, str]:
    """`updater/`・`staging/`・`downloads/`・`backups/` のパスを解決する。

    不変条件: `updater_dir` と `backups_dir` は `<base_dir>` にも `<data_dir>` にも含まれない。
    """
    norm_base = _norm_abs(server_config.BASE_DIR if base_dir is None else base_dir)
    norm_data = _norm_abs(server_config.DATA_DIR if data_dir is None else data_dir)
    env = os.environ if environ is None else environ
    target_platform = sys.platform if platform is None else str(platform)

    if not _is_within_dir(norm_data, norm_base):
        if os.path.basename(norm_data).lower() == "data":
            parent_root = os.path.dirname(norm_data)
            updater_dir = os.path.join(parent_root, "updater")
            backups_dir = os.path.join(parent_root, "backups")
        else:
            updater_dir = norm_data + "_updater"
            backups_dir = norm_data + "_backups"
    else:
        ext_data = server_config._resolve_os_external_data_dir(
            norm_base,
            env,
            target_platform=target_platform,
            use_host_home_fallback=(environ is None),
        )
        ext_norm = _norm_abs(ext_data)
        if not _is_within_dir(ext_norm, norm_base) and os.path.basename(ext_norm).lower() == "data":
            parent_root = os.path.dirname(ext_norm)
        else:
            parent_root = os.path.join(_norm_abs(tempfile.gettempdir()), "OBS_Widgets")
        updater_dir = os.path.join(parent_root, "updater")
        backups_dir = os.path.join(parent_root, "backups")

    return {
        "updater_dir": _norm_abs(updater_dir),
        "staging_dir": _norm_abs(os.path.join(updater_dir, "staging")),
        "downloads_dir": _norm_abs(os.path.join(updater_dir, "downloads")),
        "backups_dir": _norm_abs(backups_dir),
        "state_file": _norm_abs(os.path.join(updater_dir, STATE_FILENAME)),
        "lock_file": _norm_abs(os.path.join(updater_dir, LOCK_FILENAME)),
    }


# ---------------------------------------------------------------------------
# HTTPS Allowlist URL 検証 & リダイレクト全段検証
# ---------------------------------------------------------------------------


def validate_https_allowlist_url(
    url: object,
    *,
    allowed_hosts: AbstractSet[str],
    require_repo_download_path_on_github: bool = False,
    require_releases_api_path: bool = False,
) -> str:
    """HTTPS 固定・固定ホスト Allowlist・認証情報禁止・リポジトリパス制限を検証する。"""
    if not isinstance(url, str) or not url:
        raise UpdaterSecurityError("ダウンロード URL が空または文字列ではありません。", code="invalid_url")
    if _has_control_chars(url) or any(ch.isspace() for ch in url):
        raise UpdaterSecurityError("URL に空白または制御文字が含まれています。", code="invalid_url")

    parsed = urllib.parse.urlparse(url)
    if parsed.scheme.lower() != "https":
        raise UpdaterSecurityError(
            f"HTTPS 以外のスキームは拒否されました: {parsed.scheme!r}",
            code="insecure_scheme",
        )
    if parsed.username or parsed.password:
        raise UpdaterSecurityError("認証情報付き URL は拒否されました。", code="url_credentials_forbidden")
    if parsed.fragment:
        raise UpdaterSecurityError("フラグメント付き URL は拒否されました。", code="invalid_url")
    try:
        port = parsed.port
    except ValueError as exc:
        raise UpdaterSecurityError("URL のポート番号が不正です。", code="invalid_url") from exc
    if port not in (None, 443):
        raise UpdaterSecurityError(f"非標準ポート ({port}) は拒否されました。", code="disallowed_port")

    host = (parsed.hostname or "").lower()
    allowed_lower = {h.lower() for h in allowed_hosts}
    if not host or host not in allowed_lower:
        raise UpdaterSecurityError(
            f"許可されていないホストへのアクセスは拒否されました: {host!r}",
            code="disallowed_host",
        )

    if require_releases_api_path:
        if host != "api.github.com" or parsed.path != GITHUB_RELEASES_API_PATH:
            raise UpdaterSecurityError(
                "固定リポジトリの Releases API 以外のパスは拒否されました。",
                code="disallowed_repo_path",
            )

    if require_repo_download_path_on_github and host == "github.com":
        path_val = parsed.path or ""
        decoded_path = urllib.parse.unquote(path_val)
        segments = decoded_path.split("/")
        if (
            not path_val.startswith(GITHUB_RELEASE_DOWNLOAD_PREFIX)
            or "\\" in decoded_path
            or ".." in segments
        ):
            raise UpdaterSecurityError(
                "固定リポジトリの Releases ダウンロードパス以外は拒否されました。",
                code="disallowed_repo_path",
            )

    return url


class _StrictAllowlistRedirectHandler(urllib.request.HTTPRedirectHandler):
    """リダイレクト全段で HTTPS・固定ホスト Allowlist・最大回数を検証し機密ヘッダを除去する。"""

    def __init__(
        self,
        *,
        allowed_hosts: AbstractSet[str],
        require_repo_download_path_on_github: bool = False,
        require_releases_api_path: bool = False,
        max_redirects: int = MAX_REDIRECTS,
    ) -> None:
        super().__init__()
        self._allowed_hosts = frozenset(h.lower() for h in allowed_hosts)
        self._require_repo_download_path_on_github = require_repo_download_path_on_github
        self._require_releases_api_path = require_releases_api_path
        self._max_redirects = max_redirects
        self.redirect_count = 0

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self.redirect_count += 1
        if self.redirect_count > self._max_redirects:
            raise UpdaterSecurityError(
                f"リダイレクト回数が上限 ({self._max_redirects}) を超えました。",
                code="too_many_redirects",
            )
        resolved = urllib.parse.urljoin(req.full_url, str(newurl or ""))
        validate_https_allowlist_url(
            resolved,
            allowed_hosts=self._allowed_hosts,
            require_repo_download_path_on_github=self._require_repo_download_path_on_github,
            require_releases_api_path=self._require_releases_api_path,
        )
        new_req = super().redirect_request(req, fp, code, msg, headers, resolved)
        if new_req is None:
            raise UpdaterSecurityError("リダイレクト先リクエストを構築できませんでした。", code="redirect_rejected")
        # リダイレクト先へ不要な認証・Cookie ヘッダを持ち越さない
        for header_name in ("Authorization", "Cookie", "X-Widget-Token"):
            if new_req.has_header(header_name):
                new_req.remove_header(header_name)
            if header_name in new_req.unredirected_hdrs:
                del new_req.unredirected_hdrs[header_name]
        return new_req


class _RejectHttpHandler(urllib.request.BaseHandler):
    """HTTPHandler を持たせない構成で http:// を明示的にセキュリティエラーへ変換する。"""

    def http_open(self, req):
        raise UpdaterSecurityError("HTTP 通信は許可されていません（HTTPS 必須）。", code="insecure_scheme")


def build_https_opener(
    *,
    allowed_hosts: AbstractSet[str],
    require_repo_download_path_on_github: bool = False,
    require_releases_api_path: bool = False,
    ssl_context: ssl.SSLContext | None = None,
    ssl_info: dict[str, Any] | None = None,
) -> urllib.request.OpenerDirector:
    """HTTPS 証明書検証必須・HTTP 禁止・リダイレクト全段検証付きの opener を構築する。"""
    ctx = server_config.SSL_CONTEXT if ssl_context is None else ssl_context
    info = server_config.SSL_CONTEXT_INFO if ssl_info is None else ssl_info
    if ctx is None or (info is not None and not info.get("ok")):
        detail = (info or {}).get("error") or "CA 証明書ストアを利用できません"
        raise UpdaterNetworkError(
            f"TLS 証明書ストアが利用できないため更新通信を中止しました: {detail}",
            status_code=503,
            code="tls_unavailable",
            transient=False,
            category="tls",
        )
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.check_hostname = True

    redirect_handler = _StrictAllowlistRedirectHandler(
        allowed_hosts=allowed_hosts,
        require_repo_download_path_on_github=require_repo_download_path_on_github,
        require_releases_api_path=require_releases_api_path,
    )
    opener = urllib.request.OpenerDirector()
    opener.add_handler(urllib.request.ProxyHandler())
    opener.add_handler(urllib.request.UnknownHandler())
    opener.add_handler(_RejectHttpHandler())
    opener.add_handler(urllib.request.HTTPSHandler(context=ctx))
    opener.add_handler(redirect_handler)
    opener.add_handler(urllib.request.HTTPDefaultErrorHandler())
    opener.add_handler(urllib.request.HTTPErrorProcessor())
    return opener


def _classify_and_wrap_url_error(exc: Exception, *, context_label: str) -> UpdaterError:
    if isinstance(exc, UpdaterError):
        return exc
    if isinstance(exc, urllib.error.HTTPError):
        code = int(exc.code or 0)
        if code in (429, 403):
            remaining = ""
            try:
                remaining = str(exc.headers.get("X-RateLimit-Remaining") or "")
            except Exception:
                remaining = ""
            if code == 429 or remaining == "0":
                return UpdaterNetworkError(
                    f"{context_label} がレート制限に達しました (HTTP {code})。時間をおいて再試行してください。",
                    status_code=503,
                    code="rate_limit",
                    transient=True,
                )
        if code == 404:
            return UpdaterNotFoundError(f"{context_label} が見つかりませんでした (HTTP 404)。")
        if 500 <= code <= 599:
            return UpdaterNetworkError(
                f"{context_label} でサーバー一時障害が発生しました (HTTP {code})。",
                status_code=502,
                code="upstream_server_error",
                transient=True,
            )
        return UpdaterNetworkError(
            f"{context_label} の取得に失敗しました (HTTP {code})。",
            status_code=502,
            code=f"http_{code}",
            transient=False,
        )
    if isinstance(exc, ssl.SSLError):
        return UpdaterNetworkError(
            f"{context_label} の TLS 検証に失敗しました: {type(exc).__name__}",
            status_code=502,
            code="tls_error",
            transient=False,
            category="tls",
        )
    if isinstance(exc, (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, OSError)):
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, UpdaterError):
            return reason
        if isinstance(reason, ssl.SSLError):
            return UpdaterNetworkError(
                f"{context_label} の TLS 検証に失敗しました: {type(reason).__name__}",
                status_code=502,
                code="tls_error",
                transient=False,
                category="tls",
            )
        return UpdaterNetworkError(
            f"{context_label} への接続に失敗しました。ネットワーク状態を確認して再試行してください。",
            status_code=502,
            code="network_error",
            transient=True,
        )
    return UpdaterError(f"{context_label} の処理に失敗しました: {type(exc).__name__}")


def _read_url_bytes(
    url: str,
    *,
    allowed_hosts: AbstractSet[str],
    max_bytes: int,
    headers: dict[str, str] | None = None,
    require_repo_download_path_on_github: bool = False,
    require_releases_api_path: bool = False,
    timeout: float = HTTP_TIMEOUT_SEC,
    context_label: str = "更新情報",
    opener: Any = None,
    ssl_context: ssl.SSLContext | None = None,
    ssl_info: dict[str, Any] | None = None,
) -> bytes:
    validate_https_allowlist_url(
        url,
        allowed_hosts=allowed_hosts,
        require_repo_download_path_on_github=require_repo_download_path_on_github,
        require_releases_api_path=require_releases_api_path,
    )
    active_opener = (
        opener
        if opener is not None
        else build_https_opener(
            allowed_hosts=allowed_hosts,
            require_repo_download_path_on_github=require_repo_download_path_on_github,
            require_releases_api_path=require_releases_api_path,
            ssl_context=ssl_context,
            ssl_info=ssl_info,
        )
    )
    req = urllib.request.Request(url, headers=headers or {}, method="GET")
    try:
        with active_opener.open(req, timeout=timeout) as resp:
            final_url = resp.geturl() if hasattr(resp, "geturl") else url
            if final_url:
                validate_https_allowlist_url(
                    final_url,
                    allowed_hosts=allowed_hosts,
                    require_repo_download_path_on_github=require_repo_download_path_on_github,
                    require_releases_api_path=require_releases_api_path,
                )
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise UpdaterSecurityError(
                        f"{context_label} のサイズが上限 ({max_bytes} bytes) を超えました。",
                        code="response_too_large",
                    )
                chunks.append(chunk)
            return b"".join(chunks)
    except Exception as exc:
        raise _classify_and_wrap_url_error(exc, context_label=context_label) from exc


# ---------------------------------------------------------------------------
# リリース確認・SHA256SUMS 検証・署名検証フック
# ---------------------------------------------------------------------------


def select_expected_asset_name(
    version: str,
    *,
    base_dir: str | os.PathLike[str],
    platform: str | None = None,
) -> tuple[str, bool]:
    """実行形態に応じた期待 ZIP アセット名と `requires_bundled_python` を返す。"""
    parse_semver(version)
    target_platform = sys.platform if platform is None else str(platform)
    root = os.fspath(base_dir)
    if target_platform == "win32" and os.path.isfile(os.path.join(root, "python", "pythonw.exe")):
        return (f"obs-widgets-v{version}-win64.zip", True)
    return (f"obs-widgets-v{version}.zip", False)


def _select_obs_widgets_release(
    releases: Any,
    *,
    target_version: str | None = None,
) -> dict[str, Any] | None:
    if not isinstance(releases, list):
        raise UpdaterNetworkError(
            "GitHub Releases API の応答形式が不正です。",
            code="invalid_api_response",
            transient=True,
        )
    best_tuple: tuple[int, int, int] | None = None
    best_entry: dict[str, Any] | None = None
    for item in releases:
        if not isinstance(item, dict):
            continue
        if item.get("draft") or item.get("prerelease"):
            continue
        tag = item.get("tag_name")
        if not isinstance(tag, str):
            continue
        match = _TAG_RE.fullmatch(tag.strip())
        if not match:
            continue
        ver = match.group(1)
        ver_tuple = parse_semver(ver)
        if target_version is not None:
            if ver == target_version:
                return {"version": ver, "tag_name": tag.strip(), "raw": item}
            continue
        if best_tuple is None or ver_tuple > best_tuple:
            best_tuple = ver_tuple
            best_entry = {"version": ver, "tag_name": tag.strip(), "raw": item}
    return best_entry


def fetch_latest_release_info(
    *,
    current_version: str,
    base_dir: str | os.PathLike[str],
    target_version: str | None = None,
    platform: str | None = None,
    opener: Any = None,
    ssl_context: ssl.SSLContext | None = None,
    ssl_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """GitHub Releases API から `obs-widgets-vX.Y.Z` のリリース情報を取得・検証する。"""
    parse_semver(current_version)
    if target_version is not None:
        parse_semver(target_version)

    raw_bytes = _read_url_bytes(
        GITHUB_RELEASES_API_URL,
        allowed_hosts=ALLOWED_API_HOSTS,
        max_bytes=MAX_API_RESPONSE_BYTES,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"OBS-Widgets-Updater/{current_version}",
        },
        require_releases_api_path=True,
        timeout=HTTP_TIMEOUT_SEC,
        context_label="GitHub Releases API",
        opener=opener,
        ssl_context=ssl_context,
        ssl_info=ssl_info,
    )
    try:
        releases = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UpdaterNetworkError(
            "GitHub Releases API の JSON 解析に失敗しました。",
            code="invalid_api_response",
            transient=True,
        ) from exc

    selected = _select_obs_widgets_release(releases, target_version=target_version)
    if selected is None:
        if target_version is not None:
            raise UpdaterNotFoundError(
                f"指定バージョン obs-widgets-v{target_version} が GitHub Releases に見つかりません。"
            )
        return {
            "found": False,
            "current_version": current_version,
            "latest_version": "",
            "tag_name": "",
            "update_available": False,
            "checked_at": _utc_now_iso(),
        }

    rel_ver = selected["version"]
    rel_raw = selected["raw"]
    expected_asset, requires_bundled_python = select_expected_asset_name(
        rel_ver,
        base_dir=base_dir,
        platform=platform,
    )
    assets_list = rel_raw.get("assets")
    if not isinstance(assets_list, list):
        assets_list = []

    zip_asset = None
    checksums_asset = None
    sig_asset = None
    for asset in assets_list:
        if not isinstance(asset, dict):
            continue
        name = asset.get("name")
        if name == expected_asset:
            zip_asset = asset
        elif name == CHECKSUMS_ASSET_NAME:
            checksums_asset = asset
        elif name == CHECKSUMS_SIG_ASSET_NAME:
            sig_asset = asset

    if zip_asset is None:
        raise UpdaterVerificationError(
            f"リリース {selected['tag_name']} に必要な配布 ZIP ({expected_asset}) が含まれていません。",
            code="asset_missing",
        )
    if checksums_asset is None:
        raise UpdaterVerificationError(
            f"リリース {selected['tag_name']} に {CHECKSUMS_ASSET_NAME} が含まれていません。",
            code="checksums_missing",
        )

    zip_url = validate_https_allowlist_url(
        zip_asset.get("browser_download_url"),
        allowed_hosts=frozenset({"github.com"}),
        require_repo_download_path_on_github=True,
    )
    checksums_url = validate_https_allowlist_url(
        checksums_asset.get("browser_download_url"),
        allowed_hosts=frozenset({"github.com"}),
        require_repo_download_path_on_github=True,
    )
    sig_url = ""
    if sig_asset is not None and sig_asset.get("browser_download_url"):
        sig_url = validate_https_allowlist_url(
            sig_asset.get("browser_download_url"),
            allowed_hosts=frozenset({"github.com"}),
            require_repo_download_path_on_github=True,
        )

    zip_size = int(zip_asset.get("size") or 0)
    if zip_size < 0 or zip_size > MAX_ARCHIVE_BYTES:
        raise UpdaterSecurityError(
            f"配布 ZIP のサイズが上限 ({MAX_ARCHIVE_BYTES} bytes) を超えています。",
            code="archive_too_large",
        )

    html_url = str(rel_raw.get("html_url") or "")
    if html_url:
        try:
            parsed_html = urllib.parse.urlparse(html_url)
            if (
                parsed_html.scheme.lower() != "https"
                or (parsed_html.hostname or "").lower() != "github.com"
                or not parsed_html.path.startswith(f"/{GITHUB_REPO_OWNER}/{GITHUB_REPO_NAME}/releases/")
            ):
                html_url = ""
        except Exception:
            html_url = ""

    raw_notes = rel_raw.get("body")
    release_notes = raw_notes[:4000] if isinstance(raw_notes, str) else ""

    return {
        "found": True,
        "current_version": current_version,
        "latest_version": rel_ver,
        "tag_name": selected["tag_name"],
        "update_available": compare_semver(rel_ver, current_version) > 0,
        "asset_name": expected_asset,
        "asset_size": zip_size,
        "download_url": zip_url,
        "checksums_url": checksums_url,
        "signature_url": sig_url,
        "requires_bundled_python": requires_bundled_python,
        "html_url": html_url,
        "published_at": str(rel_raw.get("published_at") or ""),
        "release_notes": release_notes,
        "checked_at": _utc_now_iso(),
    }


def parse_sha256sums(text: str) -> dict[str, str]:
    """`SHA256SUMS.txt` を厳格にパースし `{filename: sha256_lower}` を返す。"""
    if not isinstance(text, str) or not text.strip():
        raise UpdaterVerificationError("SHA256SUMS.txt が空です。", code="checksums_invalid")
    entries: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = _SHA256_LINE_RE.fullmatch(line)
        if not match:
            raise UpdaterVerificationError("SHA256SUMS.txt の書式が不正です。", code="checksums_invalid")
        digest = match.group(1).lower()
        filename = match.group(2).strip()
        if (
            not filename
            or _has_control_chars(filename)
            or "/" in filename
            or "\\" in filename
            or filename in (".", "..")
            or ".." in filename
        ):
            raise UpdaterVerificationError(
                f"SHA256SUMS.txt に不正なファイル名が含まれています: {filename!r}",
                code="checksums_invalid",
            )
        if filename in entries:
            raise UpdaterVerificationError(
                f"SHA256SUMS.txt に重複エントリがあります: {filename!r}",
                code="checksums_invalid",
            )
        entries[filename] = digest
    if not entries:
        raise UpdaterVerificationError("SHA256SUMS.txt に有効なハッシュがありません。", code="checksums_invalid")
    return entries


def validate_key_id(key_id: object) -> str:
    """署名・公開鍵ピン留めに用いる `key_id` を厳格検証する。"""
    if not isinstance(key_id, str):
        raise ValueError("key_id must be a string")
    if not _KEY_ID_RE.fullmatch(key_id) or ".." in key_id:
        raise ValueError(f"invalid key_id: {key_id!r}")
    return key_id


def decode_strict_base64(value: object, *, expected_len: int, label: str = "value") -> bytes:
    """標準 Base64 を厳格デコードし、正規再エンコード一致と固定バイト長を検証する。"""
    if not isinstance(value, str) or not value or not value.isascii():
        raise ValueError(f"{label} must be a non-empty ASCII Base64 string")
    if any(ch.isspace() for ch in value):
        raise ValueError(f"{label} must not contain whitespace")
    try:
        raw = base64.b64decode(value.encode("ascii"), validate=True)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"{label} is not valid Base64") from exc
    if len(raw) != expected_len:
        raise ValueError(f"{label} length must be {expected_len} bytes (got {len(raw)})")
    if base64.b64encode(raw).decode("ascii") != value:
        raise ValueError(f"{label} is not canonical standard Base64")
    return raw


def normalize_pinned_public_keys(public_keys: Mapping[str, str]) -> dict[str, bytes]:
    """ピン留め公開鍵マップ `{key_id: base64_32B}` を検証して `{key_id: raw_32B}` へ変換する。"""
    if not isinstance(public_keys, Mapping):
        raise UpdaterVerificationError(
            f"ピン留め公開鍵の設定形式が不正です。{SIGNATURE_RECOVERY_GUIDANCE}",
            code="public_key_invalid",
        )
    normalized: dict[str, bytes] = {}
    for raw_key_id, raw_b64 in public_keys.items():
        try:
            key_id = validate_key_id(raw_key_id)
            pk_bytes = decode_strict_base64(
                raw_b64,
                expected_len=server_ed25519.PUBLIC_KEY_BYTES,
                label=f"public_key[{key_id}]",
            )
            point = server_ed25519._point_decompress(pk_bytes)
            if point is None or server_ed25519._is_small_order_point(point):
                raise ValueError("invalid Ed25519 public key point")
        except ValueError as exc:
            raise UpdaterVerificationError(
                f"ピン留め公開鍵の設定が不正です ({raw_key_id!r})。{SIGNATURE_RECOVERY_GUIDANCE}",
                code="public_key_invalid",
            ) from exc
        normalized[key_id] = pk_bytes
    return normalized


def parse_signature_file(signature_bytes: bytes) -> dict[str, bytes]:
    """`SHA256SUMS.txt.sig` を厳格にパースし `{key_id: raw_64B_signature}` を返す。

    形式（UTF-8・1 行 1 署名・空行無視・上限 8 行・上限 8KB）:
        ed25519:<key_id>:<base64_raw_64B_signature>
    不正書式行・非 UTF-8・制御文字・重複 `key_id`・非正規 Base64・バイト長不正は fail-closed で拒否する。
    """
    if not isinstance(signature_bytes, (bytes, bytearray, memoryview)):
        raise UpdaterVerificationError(
            f"{CHECKSUMS_SIG_ASSET_NAME} の形式が不正です。{SIGNATURE_RECOVERY_GUIDANCE}",
            code="signature_invalid",
        )
    raw_bytes = bytes(signature_bytes)
    if not raw_bytes:
        raise UpdaterVerificationError(
            f"署名検証が有効ですが {CHECKSUMS_SIG_ASSET_NAME} が空です。{SIGNATURE_RECOVERY_GUIDANCE}",
            code="signature_missing",
        )
    if len(raw_bytes) > MAX_SIGNATURE_BYTES:
        raise UpdaterVerificationError(
            f"{CHECKSUMS_SIG_ASSET_NAME} のサイズが上限 ({MAX_SIGNATURE_BYTES} bytes) を超えています。{SIGNATURE_RECOVERY_GUIDANCE}",
            code="signature_invalid",
        )
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise UpdaterVerificationError(
            f"{CHECKSUMS_SIG_ASSET_NAME} の文字コードが不正です。{SIGNATURE_RECOVERY_GUIDANCE}",
            code="signature_invalid",
        ) from exc
    if any((ord(ch) < 0x20 and ch not in ("\r", "\n")) or ord(ch) == 0x7F for ch in text):
        raise UpdaterVerificationError(
            f"{CHECKSUMS_SIG_ASSET_NAME} に不正な制御文字が含まれています。{SIGNATURE_RECOVERY_GUIDANCE}",
            code="signature_invalid",
        )

    entries: dict[str, bytes] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if len(entries) >= MAX_SIGNATURE_LINES:
            raise UpdaterVerificationError(
                f"{CHECKSUMS_SIG_ASSET_NAME} の署名行数が上限 ({MAX_SIGNATURE_LINES} 行) を超えています。{SIGNATURE_RECOVERY_GUIDANCE}",
                code="signature_invalid",
            )
        match = _SIG_LINE_RE.fullmatch(line)
        if not match:
            raise UpdaterVerificationError(
                f"{CHECKSUMS_SIG_ASSET_NAME} の書式が不正です。{SIGNATURE_RECOVERY_GUIDANCE}",
                code="signature_invalid",
            )
        key_id = match.group(1)
        b64_sig = match.group(2)
        try:
            validate_key_id(key_id)
            sig_raw = decode_strict_base64(
                b64_sig,
                expected_len=server_ed25519.SIGNATURE_BYTES,
                label=f"signature[{key_id}]",
            )
        except ValueError as exc:
            raise UpdaterVerificationError(
                f"{CHECKSUMS_SIG_ASSET_NAME} の署名エンコードが不正です。{SIGNATURE_RECOVERY_GUIDANCE}",
                code="signature_invalid",
            ) from exc
        if key_id in entries:
            raise UpdaterVerificationError(
                f"{CHECKSUMS_SIG_ASSET_NAME} に重複する key_id ({key_id}) が含まれています。{SIGNATURE_RECOVERY_GUIDANCE}",
                code="signature_invalid",
            )
        entries[key_id] = sig_raw

    if not entries:
        raise UpdaterVerificationError(
            f"{CHECKSUMS_SIG_ASSET_NAME} に有効な署名行がありません。{SIGNATURE_RECOVERY_GUIDANCE}",
            code="signature_invalid",
        )
    return entries


def verify_checksums_signature_if_configured(
    checksums_bytes: bytes,
    signature_bytes: bytes | None,
    *,
    public_keys: Mapping[str, str] | None = None,
    verifier: Callable[[bytes, bytes, bytes], bool] | None = None,
) -> dict[str, Any]:
    """`SHA256SUMS.txt` 生バイト列に対する Ed25519 署名検証（Phase 3 / Issue #232）。

    `PINNED_RELEASE_PUBLIC_KEYS`（または明示 `public_keys`）が空の場合のみスキップを返し、
    1 件以上設定されている場合は fail-closed で検証を必須化する。
    複数鍵の移行期には二重署名された `.sig` に対してピン留め済み `key_id` のいずれか 1 件以上で
    検証が成立すれば合格とする。
    """
    raw_keys = PINNED_RELEASE_PUBLIC_KEYS if public_keys is None else public_keys
    if not isinstance(raw_keys, Mapping):
        raise UpdaterVerificationError(
            f"ピン留め公開鍵の設定形式が不正です。{SIGNATURE_RECOVERY_GUIDANCE}",
            code="public_key_invalid",
        )
    if not raw_keys:
        return {
            "verified": False,
            "skipped": True,
            "reason": "public_key_not_configured",
            "verified_key_ids": [],
        }

    pinned = normalize_pinned_public_keys(raw_keys)
    if not signature_bytes:
        raise UpdaterVerificationError(
            f"署名検証が有効ですが {CHECKSUMS_SIG_ASSET_NAME} が見つかりません。{SIGNATURE_RECOVERY_GUIDANCE}",
            code="signature_missing",
        )

    parsed_sigs = parse_signature_file(signature_bytes)
    verify_fn = server_ed25519.verify_ed25519 if verifier is None else verifier
    verified_key_ids: list[str] = []
    for key_id, sig_raw in parsed_sigs.items():
        pk_raw = pinned.get(key_id)
        if pk_raw is None:
            continue
        try:
            ok = bool(verify_fn(checksums_bytes, sig_raw, pk_raw))
        except UpdaterError:
            raise
        except Exception as exc:
            raise UpdaterVerificationError(
                f"{CHECKSUMS_ASSET_NAME} の署名検証中にエラーが発生しました: {type(exc).__name__}。{SIGNATURE_RECOVERY_GUIDANCE}",
                code="signature_invalid",
            ) from exc
        if ok:
            verified_key_ids.append(key_id)

    if not verified_key_ids:
        raise UpdaterVerificationError(
            f"{CHECKSUMS_ASSET_NAME} の Ed25519 署名検証に失敗しました。"
            f"改ざんまたは署名鍵不一致の可能性があるため更新を中止しました。{SIGNATURE_RECOVERY_GUIDANCE}",
            code="signature_invalid",
        )

    return {
        "verified": True,
        "skipped": False,
        "reason": "verified",
        "key_id": verified_key_ids[0],
        "verified_key_ids": verified_key_ids,
    }


def download_and_verify_zip(
    url: str,
    dest_path: str,
    expected_sha256: str,
    *,
    max_bytes: int = MAX_ARCHIVE_BYTES,
    expected_size: int | None = None,
    opener: Any = None,
    ssl_context: ssl.SSLContext | None = None,
    ssl_info: dict[str, Any] | None = None,
    timeout: float = DOWNLOAD_TIMEOUT_SEC,
) -> str:
    """固定 Allowlist URL から `.part` へストリーム取得し SHA-256 照合する。失敗時は `.part` を即削除。"""
    expected_norm = str(expected_sha256 or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected_norm):
        raise UpdaterVerificationError("期待する SHA-256 ハッシュ形式が不正です。", code="checksums_invalid")

    validate_https_allowlist_url(
        url,
        allowed_hosts=ALLOWED_DOWNLOAD_HOSTS,
        require_repo_download_path_on_github=True,
    )
    active_opener = (
        opener
        if opener is not None
        else build_https_opener(
            allowed_hosts=ALLOWED_DOWNLOAD_HOSTS,
            require_repo_download_path_on_github=True,
            ssl_context=ssl_context,
            ssl_info=ssl_info,
        )
    )
    os.makedirs(os.path.dirname(os.path.abspath(dest_path)), exist_ok=True)
    part_path = dest_path + ".part"
    if os.path.lexists(part_path):
        os.unlink(part_path)

    hasher = hashlib.sha256()
    total = 0
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "OBS-Widgets-Updater"},
        method="GET",
    )
    try:
        with active_opener.open(req, timeout=timeout) as resp, open(part_path, "wb") as out:
            final_url = resp.geturl() if hasattr(resp, "geturl") else url
            if final_url:
                validate_https_allowlist_url(
                    final_url,
                    allowed_hosts=ALLOWED_DOWNLOAD_HOSTS,
                    require_repo_download_path_on_github=True,
                )
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise UpdaterSecurityError(
                        f"ダウンロードサイズが上限 ({max_bytes} bytes) を超えました。",
                        code="archive_too_large",
                    )
                hasher.update(chunk)
                out.write(chunk)
            out.flush()
            try:
                os.fsync(out.fileno())
            except OSError:
                pass
        if expected_size is not None and expected_size > 0 and total != expected_size:
            raise UpdaterNetworkError(
                f"ダウンロードが途中で中断されました (期待: {expected_size} bytes, 取得: {total} bytes)。",
                code="download_truncated",
                transient=True,
            )
        actual_hex = hasher.hexdigest().lower()
        if not hmac.compare_digest(actual_hex, expected_norm):
            raise UpdaterVerificationError(
                "SHA-256 ハッシュが一致しません。破損または改ざんの可能性があるため更新を中止しました。",
                code="sha256_mismatch",
            )
        os.replace(part_path, dest_path)
        return actual_hex
    except Exception as exc:
        try:
            if os.path.lexists(part_path):
                os.unlink(part_path)
        except OSError:
            pass
        raise _classify_and_wrap_url_error(exc, context_label="配布パッケージ ZIP") from exc


# ---------------------------------------------------------------------------
# ディスク容量事前検査 & 安全 ZIP 展開
# ---------------------------------------------------------------------------


def compute_directory_size(path: str) -> int:
    """シンボリックリンクを辿らずにディレクトリ配下の合計バイト数を返す。"""
    if not path or not os.path.isdir(path) or os.path.islink(path):
        return 0
    total = 0
    for root, dirnames, filenames in os.walk(path, followlinks=False):
        dirnames[:] = [d for d in dirnames if not os.path.islink(os.path.join(root, d))]
        for name in filenames:
            full = os.path.join(root, name)
            try:
                if os.path.islink(full):
                    continue
                total += os.path.getsize(full)
            except OSError:
                continue
    return total


def _existing_ancestor(path: str) -> str:
    cur = _norm_abs(path)
    while cur and not os.path.exists(cur):
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return cur


def check_disk_space_for_update(
    *,
    zip_size: int,
    current_install_size: int,
    paths: Sequence[str],
    disk_usage_fn: Callable[[str], Any] = shutil.disk_usage,
    margin_bytes: int = DISK_SPACE_MARGIN_BYTES,
) -> int:
    """必要空き容量 (`ZIP*3 + 現行サイズ + 100MB`) を全対象ボリュームで確認する。"""
    required = max(0, int(zip_size)) * 3 + max(0, int(current_install_size)) + max(0, int(margin_bytes))
    checked_devs: set[int] = set()
    for p in paths:
        target = _existing_ancestor(p)
        try:
            dev = os.stat(target).st_dev
        except OSError:
            dev = None
        if dev is not None and dev in checked_devs:
            continue
        if dev is not None:
            checked_devs.add(dev)
        try:
            usage = disk_usage_fn(target)
        except OSError as exc:
            raise UpdaterDiskSpaceError(
                f"ディスク空き容量の確認に失敗しました ({target}): {type(exc).__name__}",
            ) from exc
        if int(usage.free) < required:
            need_mb = max(1, (required + 1024 * 1024 - 1) // (1024 * 1024))
            free_mb = max(0, int(usage.free) // (1024 * 1024))
            raise UpdaterDiskSpaceError(
                f"ディスク空き容量が不足しています（必要: 約 {need_mb} MB / 空き: 約 {free_mb} MB）。"
                "空き容量を確保してから再実行してください。",
            )
    return required


def validate_zip_member_name(raw_name: str, *, is_dir: bool = False) -> str:
    """ZipSlip・絶対パス・バックスラッシュ・ドライブ文字を拒否する。"""
    if not isinstance(raw_name, str) or not raw_name:
        raise UpdaterSecurityError("ZIP エントリ名が空です。", code="unsafe_zip_member")
    if "\x00" in raw_name:
        raise UpdaterSecurityError("ZIP エントリ名に NUL バイトが含まれています。", code="unsafe_zip_member")
    if "\\" in raw_name:
        raise UpdaterSecurityError("ZIP エントリ名にバックスラッシュが含まれています。", code="unsafe_zip_member")
    if raw_name.startswith("/"):
        raise UpdaterSecurityError("ZIP エントリ名が絶対パスです。", code="unsafe_zip_member")
    if _WIN_DRIVE_RE.match(raw_name):
        raise UpdaterSecurityError("ZIP エントリ名にドライブ文字が含まれています。", code="unsafe_zip_member")

    trimmed = raw_name.rstrip("/") if is_dir else raw_name
    if not trimmed:
        if is_dir:
            return ""
        raise UpdaterSecurityError("ZIP エントリ名が不正です。", code="unsafe_zip_member")
    parts = trimmed.split("/")
    for part in parts:
        if part in ("", ".", ".."):
            raise UpdaterSecurityError(
                f"ZIP エントリ名に不正なパス要素が含まれています: {raw_name!r}",
                code="unsafe_zip_member",
            )
    return "/".join(parts)


def safe_extract_release_zip(
    zip_path: str,
    dest_dir: str,
    *,
    expected_version: str,
    requires_bundled_python: bool = False,
    max_files: int = MAX_EXTRACTED_FILES,
    max_bytes: int = MAX_EXTRACTED_BYTES,
) -> str:
    """ZipSlip・symlink・特殊ファイル・重複・Zip Bomb 防御付きで ZIP を展開し、`obs-widgets/` パスを返す。"""
    parse_semver(expected_version)
    dest_root = Path(dest_dir).resolve()
    dest_root.mkdir(parents=True, exist_ok=True)

    extracted_files = 0
    extracted_bytes = 0
    seen_lower: set[str] = set()

    try:
        zf_ctx = zipfile.ZipFile(zip_path, "r")
    except (zipfile.BadZipFile, OSError) as exc:
        raise UpdaterVerificationError(
            "配布 ZIP ファイルが破損しているか開けません。",
            code="corrupt_zip",
        ) from exc

    with zf_ctx as zf:
        for info in zf.infolist():
            mode = info.external_attr >> 16
            if stat.S_ISLNK(mode):
                raise UpdaterSecurityError(
                    f"ZIP 内に禁止されたシンボリックリンクが含まれています: {info.filename!r}",
                    code="unsafe_zip_member",
                )
            if stat.S_IFMT(mode) != 0 and not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
                raise UpdaterSecurityError(
                    f"ZIP 内に許可されない特殊ファイルが含まれています: {info.filename!r}",
                    code="unsafe_zip_member",
                )

            is_dir = info.is_dir() or stat.S_ISDIR(mode)
            rel_posix = validate_zip_member_name(info.filename, is_dir=is_dir)
            if not rel_posix:
                continue

            target = (dest_root / rel_posix).resolve()
            if not target.is_relative_to(dest_root) or target == dest_root:
                raise UpdaterSecurityError(
                    f"ZIP エントリが展開先ディレクトリ外を指しています: {info.filename!r}",
                    code="unsafe_zip_member",
                )

            cur = dest_root
            for part in rel_posix.split("/")[:-1]:
                cur = cur / part
                if cur.exists() and cur.is_symlink():
                    raise UpdaterSecurityError("展開先にシンボリックリンクが存在します。", code="unsafe_zip_member")

            if is_dir:
                target.mkdir(parents=True, exist_ok=True)
                continue

            lower_key = rel_posix.lower()
            if lower_key in seen_lower:
                raise UpdaterSecurityError(
                    f"ZIP 内に大文字小文字が衝突する重複ファイルがあります: {info.filename!r}",
                    code="unsafe_zip_member",
                )
            seen_lower.add(lower_key)

            extracted_files += 1
            if extracted_files > max_files:
                raise UpdaterSecurityError(
                    f"ZIP 内ファイル数が上限 ({max_files}) を超えています。",
                    code="zip_bomb_detected",
                )

            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, target.open("wb") as dst:
                while True:
                    chunk = src.read(65536)
                    if not chunk:
                        break
                    extracted_bytes += len(chunk)
                    if extracted_bytes > max_bytes:
                        raise UpdaterSecurityError(
                            f"ZIP 展開サイズが上限 ({max_bytes} bytes) を超えています。",
                            code="zip_bomb_detected",
                        )
                    dst.write(chunk)

    app_root = dest_root / OBS_WIDGETS_ARCHIVE_ROOT
    if not app_root.is_dir() or app_root.is_symlink():
        raise UpdaterVerificationError(
            f"配布 ZIP 内にルートフォルダ '{OBS_WIDGETS_ARCHIVE_ROOT}/' が見つかりません。",
            code="missing_archive_root",
        )

    required = list(REQUIRED_COMMON_FILES)
    if requires_bundled_python:
        required.extend(REQUIRED_WIN_PYTHON_FILES)
    for req_rel in required:
        req_path = (app_root / req_rel).resolve()
        if not req_path.is_relative_to(app_root) or not req_path.is_file():
            raise UpdaterVerificationError(
                f"配布 ZIP に必須ファイルが不足しています: {req_rel}",
                code="required_file_missing",
            )

    marker = server_version.read_package_marker(app_root)
    if (
        marker is None
        or marker.get("package") != server_version.EXPECTED_PACKAGE_NAME
        or marker.get("version") != expected_version
    ):
        raise UpdaterVerificationError(
            "展開したパッケージマーカーの種別またはバージョンが一致しません。",
            code="package_marker_mismatch",
        )

    return str(app_root)


# ---------------------------------------------------------------------------
# state.json / update.lock / バックアップ管理
# ---------------------------------------------------------------------------


def write_updater_state(updater_dir: str, state: dict[str, Any]) -> dict[str, Any]:
    """`state.json` を単一ロック・fsync・原子置換で永続化し、破損通知フラグをクリアする (ST-2/ST-4)。"""
    norm_dir = _norm_abs(updater_dir)
    state_path = os.path.join(norm_dir, STATE_FILENAME)
    payload = dict(state)
    payload["updated_at"] = _utc_now_iso()
    with _UPDATER_LOCK:
        _atomic_write_json(state_path, payload, mode=0o600)
        _STATE_CORRUPT_NOTICES.pop(norm_dir, None)
    return payload


def read_updater_state(updater_dir: str) -> dict[str, Any] | None:
    """`state.json` を例外安全に読み込む。破損時は退避リネーム＋警告記録でクラッシュさせない (ST-2)。"""
    norm_dir = _norm_abs(updater_dir)
    state_path = os.path.join(norm_dir, STATE_FILENAME)
    if not os.path.lexists(state_path):
        return None
    try:
        if os.path.islink(state_path) or not os.path.isfile(state_path):
            raise ValueError("state.json is not a regular file")
        with open(state_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            raise ValueError("state.json root is not an object")
        return data
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        quarantine_name = f"{STATE_FILENAME}.corrupt.{_timestamp_slug()}.{secrets.token_hex(3)}"
        quarantine_path = os.path.join(norm_dir, quarantine_name)
        try:
            os.replace(state_path, quarantine_path)
        except OSError:
            quarantine_path = ""
        notice = {
            "quarantined_file": os.path.basename(quarantine_path) if quarantine_path else "",
            "reason": type(exc).__name__,
            "message": "前回の更新状態ファイル (state.json) が破損していたため退避しました。",
            "detected_at": _utc_now_iso(),
        }
        with _UPDATER_LOCK:
            _STATE_CORRUPT_NOTICES[norm_dir] = notice
        print(f"[updater] 警告: state.json が破損していたため退避しました ({type(exc).__name__})", file=sys.stderr)
        return None


def _restore_state_snapshot(updater_dir: str, snapshot: dict[str, Any] | None) -> None:
    """spawn失敗時にapplying書込前のstate.jsonへ戻す（未存在なら削除）(T2)。"""
    state_path = os.path.join(_norm_abs(updater_dir), STATE_FILENAME)
    try:
        if snapshot is None:
            if os.path.isfile(state_path) and not os.path.islink(state_path):
                os.remove(state_path)
        else:
            write_updater_state(updater_dir, dict(snapshot))
    except OSError:
        pass


def get_corrupt_state_notice(updater_dir: str) -> dict[str, str] | None:
    norm_dir = _norm_abs(updater_dir)
    with _UPDATER_LOCK:
        notice = _STATE_CORRUPT_NOTICES.get(norm_dir)
        return dict(notice) if notice is not None else None


def clear_corrupt_state_notice(updater_dir: str) -> None:
    norm_dir = _norm_abs(updater_dir)
    with _UPDATER_LOCK:
        _STATE_CORRUPT_NOTICES.pop(norm_dir, None)


def acquire_update_lock(
    updater_dir: str,
    *,
    pid: int | None = None,
    role: str = "server",
    to_version: str = "",
) -> str:
    """`update.lock` を `O_CREAT | O_EXCL` で排他取得する。死亡 PID の古いロックのみ自動回収。"""
    norm_dir = _norm_abs(updater_dir)
    os.makedirs(norm_dir, exist_ok=True)
    lock_path = os.path.join(norm_dir, LOCK_FILENAME)
    owner_pid = os.getpid() if pid is None else int(pid)
    payload = {
        "pid": owner_pid,
        "role": role,
        "to_version": to_version,
        "acquired_at": _utc_now_iso(),
    }
    raw = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")

    for attempt in range(2):
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            try:
                os.write(fd, raw)
            finally:
                os.close(fd)
            return lock_path
        except FileExistsError:
            stale = False
            try:
                with open(lock_path, "r", encoding="utf-8") as fh:
                    existing = json.load(fh)
                existing_pid = existing.get("pid") if isinstance(existing, dict) else None
                if not _is_process_alive_best_effort(existing_pid):
                    stale = True
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                stale = True
            if stale and attempt == 0:
                try:
                    os.unlink(lock_path)
                except OSError:
                    pass
                continue
            raise UpdaterBusyError(
                "別のアップデート処理が進行中です。完了までお待ちください。",
            )
    raise UpdaterBusyError("アップデートロックを取得できませんでした。")


def release_update_lock(updater_dir: str, *, expected_pid: int | None = None) -> None:
    lock_path = os.path.join(_norm_abs(updater_dir), LOCK_FILENAME)
    if not os.path.lexists(lock_path):
        return
    if expected_pid is not None:
        try:
            with open(lock_path, "r", encoding="utf-8") as fh:
                existing = json.load(fh)
            if isinstance(existing, dict) and existing.get("pid") not in (None, expected_pid):
                return
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            pass
    try:
        os.unlink(lock_path)
    except OSError:
        pass


def is_update_lock_active(updater_dir: str) -> bool:
    lock_path = os.path.join(_norm_abs(updater_dir), LOCK_FILENAME)
    if not os.path.isfile(lock_path) or os.path.islink(lock_path):
        return False
    try:
        with open(lock_path, "r", encoding="utf-8") as fh:
            existing = json.load(fh)
        existing_pid = existing.get("pid") if isinstance(existing, dict) else None
        return _is_process_alive_best_effort(existing_pid)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False


def list_valid_backups(backups_dir: str) -> list[dict[str, Any]]:
    """有効なバックアップ一覧（`backup_meta.json` + `app/` 完備）を新しい順で返す。"""
    norm_backups = _norm_abs(backups_dir)
    if not os.path.isdir(norm_backups):
        return []
    items: list[dict[str, Any]] = []
    try:
        entries = list(os.scandir(norm_backups))
    except OSError:
        return []
    for entry in entries:
        try:
            if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                continue
        except OSError:
            continue
        meta_path = os.path.join(entry.path, BACKUP_META_FILENAME)
        app_dir = os.path.join(entry.path, "app")
        if os.path.islink(meta_path) or not os.path.isfile(meta_path) or not os.path.isdir(app_dir):
            continue
        try:
            with open(meta_path, "r", encoding="utf-8") as fh:
                meta = json.load(fh)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        if not isinstance(meta, dict):
            continue
        from_ver = str(meta.get("from_version") or "")
        created_at = str(meta.get("created_at") or "")
        sort_ts = 0.0
        try:
            sort_ts = float(meta.get("created_epoch") or os.path.getmtime(meta_path))
        except (TypeError, ValueError, OSError):
            sort_ts = 0.0
        items.append(
            {
                "backup_id": entry.name,
                "path": _norm_abs(entry.path),
                "from_version": from_ver,
                "to_version": str(meta.get("to_version") or ""),
                "created_at": created_at,
                "created_epoch": sort_ts,
                "launcher_changed": bool(meta.get("launcher_changed", False)),
                "config_snapshot_count": int(meta.get("config_snapshot_count") or 0),
                "backed_up_entries": list(meta.get("backed_up_entries") or []),
            }
        )
    items.sort(key=lambda x: (x["created_epoch"], x["backup_id"]), reverse=True)
    return items


def prune_backups(
    backups_dir: str,
    *,
    max_generations: int = MAX_BACKUP_GENERATIONS,
    protected_dirs: Sequence[str] = (),
) -> list[str]:
    """有効バックアップを新しい順に `max_generations` 件残し、超過分を削除する。保護対象は残す。"""
    limit = max(0, int(max_generations))
    protected_real = {os.path.normcase(os.path.realpath(p)) for p in protected_dirs if p}
    backups = list_valid_backups(backups_dir)
    removed: list[str] = []
    kept = 0
    for item in backups:
        b_path = item["path"]
        is_protected = os.path.normcase(os.path.realpath(b_path)) in protected_real
        if kept < limit:
            kept += 1
            continue
        if is_protected:
            continue
        try:
            _remove_tree_safe(b_path)
            removed.append(item["backup_id"])
        except OSError as exc:
            print(f"[updater] 警告: 古いバックアップ削除に失敗しました ({item['backup_id']}: {type(exc).__name__})", file=sys.stderr)
    return removed


def _resolve_backup_by_id(backups_dir: str, backup_id: str | None) -> dict[str, Any]:
    backups = list_valid_backups(backups_dir)
    if not backups:
        raise UpdaterNotFoundError("復元可能なローカルバックアップが見つかりません。", code="backup_not_found")
    if backup_id is None or str(backup_id).strip() == "":
        return backups[0]
    cleaned = str(backup_id).strip()
    if not _SAFE_BACKUP_ID_RE.fullmatch(cleaned) or ".." in cleaned:
        raise UpdaterInputError("バックアップ ID の形式が不正です。", code="invalid_backup_id")
    for item in backups:
        if item["backup_id"] == cleaned:
            return item
    raise UpdaterNotFoundError(f"指定されたバックアップが見つかりません: {cleaned}", code="backup_not_found")


# ---------------------------------------------------------------------------
# 電源断・中断時の未完トランザクション起動時検知・復旧
# ---------------------------------------------------------------------------


def _copy_entry(src: str, dst: str) -> None:
    if os.path.islink(src):
        return
    if os.path.isdir(src):
        if os.path.lexists(dst):
            _remove_tree_safe(dst)
        shutil.copytree(src, dst, symlinks=False)
    elif os.path.isfile(src):
        parent = os.path.dirname(os.path.abspath(dst))
        os.makedirs(parent, exist_ok=True)
        fd, tmp_dst = tempfile.mkstemp(prefix=".restore.tmp.", dir=parent)
        os.close(fd)
        try:
            shutil.copy2(src, tmp_dst)
            os.replace(tmp_dst, dst)
        except Exception:
            try:
                if os.path.lexists(tmp_dst):
                    os.unlink(tmp_dst)
            except OSError:
                pass
            raise


def _restore_app_from_backup_dir(
    install_dir: str,
    backup_dir: str,
    *,
    staged_entries: Sequence[str] = (),
) -> list[str]:
    """バックアップ `<backup_dir>/app/` から `<install_dir>` を復元する（未知ファイル・data/・.git 保護）。"""
    app_backup = os.path.join(_norm_abs(backup_dir), "app")
    meta_path = os.path.join(_norm_abs(backup_dir), BACKUP_META_FILENAME)
    if not os.path.isdir(app_backup) or not os.path.isfile(meta_path):
        raise FileNotFoundError(f"backup contents incomplete: {backup_dir}")
    with open(meta_path, "r", encoding="utf-8") as fh:
        meta = json.load(fh)
    backed_up = set(meta.get("backed_up_entries") or [])
    if not backed_up:
        backed_up = set(os.listdir(app_backup))
    norm_install = _norm_abs(install_dir)

    # 新版でのみ追加された管理対象エントリを除去
    for name in staged_entries:
        if name in PROTECTED_NEVER_TOUCH_ENTRIES or name in backed_up:
            continue
        if "/" in name or "\\" in name or name in ("", ".", ".."):
            continue
        target = os.path.join(norm_install, name)
        if os.path.lexists(target):
            _remove_tree_safe(target)

    restored: list[str] = []
    for name in sorted(os.listdir(app_backup)):
        if name in PROTECTED_NEVER_TOUCH_ENTRIES:
            continue
        if "/" in name or "\\" in name or name in ("", ".", ".."):
            continue
        src = os.path.join(app_backup, name)
        dst = os.path.join(norm_install, name)
        _copy_entry(src, dst)
        restored.append(name)
    return restored


def _is_install_complete_for_version(install_dir: str, target_version: str) -> bool:
    if not target_version or not server_version.is_valid_semver(target_version):
        return False
    marker = server_version.read_package_marker(install_dir)
    if (
        marker is None
        or marker.get("package") != server_version.EXPECTED_PACKAGE_NAME
        or marker.get("version") != target_version
    ):
        return False
    for rel in REQUIRED_COMMON_FILES:
        if not os.path.isfile(os.path.join(install_dir, rel)):
            return False
    return True


def recover_unfinished_transaction_on_startup(
    *,
    base_dir: str | os.PathLike[str] | None = None,
    data_dir: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """サーバー起動時に `state.json` の `phase=="applying"` 残留を検知して安全復旧する。"""
    norm_base = _norm_abs(server_config.BASE_DIR if base_dir is None else base_dir)
    norm_data = _norm_abs(server_config.DATA_DIR if data_dir is None else data_dir)
    dirs = resolve_updater_dirs(norm_base, norm_data)
    updater_dir = dirs["updater_dir"]
    state = read_updater_state(updater_dir)
    if not state or state.get("phase") != "applying":
        return {"action": "none"}

    helper_pid = state.get("helper_pid")
    if _is_process_alive_best_effort(helper_pid):
        # ヘルパー稼働中（例: 新版起動後のヘルスチェック中）は干渉しない
        return {"action": "helper_running", "helper_pid": helper_pid}

    subphase = str(state.get("subphase") or "")
    to_ver = str(state.get("to_version") or "")
    from_ver = str(state.get("from_version") or "")
    backup_dir = str(state.get("backup_dir") or "")
    staging_dir = str(state.get("staging_dir") or "")
    staged_entries = list(state.get("staged_entries") or [])

    if subphase == "health_check" and _is_install_complete_for_version(norm_base, to_ver):
        updated = dict(state)
        updated.update(
            {
                "phase": "completed",
                "subphase": "done",
                "completed_at": _utc_now_iso(),
                "endroll_recopy_notice": True,
                "note": "recovered_completion_after_helper_exit",
            }
        )
        write_updater_state(updater_dir, updated)
        release_update_lock(updater_dir)
        if staging_dir and _is_within_dir(staging_dir, dirs["staging_dir"]):
            try:
                _remove_tree_safe(staging_dir)
            except OSError:
                pass
        prune_backups(dirs["backups_dir"], max_generations=MAX_BACKUP_GENERATIONS)
        return {"action": "finalized_completed", "version": to_ver}

    if backup_dir and os.path.isdir(os.path.join(backup_dir, "app")):
        try:
            _restore_app_from_backup_dir(norm_base, backup_dir, staged_entries=staged_entries)
            updated = dict(state)
            updated.update(
                {
                    "phase": "recovered",
                    "subphase": "done",
                    "recovered_at": _utc_now_iso(),
                    "error_code": "interrupted_transaction",
                    "error_message": (
                        f"前回の更新処理（v{from_ver} → v{to_ver}）が中断されたため、"
                        "バックアップから自動復旧しました。"
                    ),
                }
            )
            write_updater_state(updater_dir, updated)
            release_update_lock(updater_dir)
            if staging_dir and _is_within_dir(staging_dir, dirs["staging_dir"]):
                try:
                    _remove_tree_safe(staging_dir)
                except OSError:
                    pass
            return {"action": "restored_from_backup", "backup_dir": backup_dir}
        except Exception as exc:
            updated = dict(state)
            updated.update(
                {
                    "phase": "rollback_failed",
                    "subphase": "failed",
                    "error_code": "startup_recovery_failed",
                    "error_message": "中断された更新の自動復旧に失敗しました。",
                    "rollback_error": type(exc).__name__,
                    "backup_dir": backup_dir,
                    "recovery_instructions": (
                        f"バックアップフォルダ（{backup_dir}/app）は削除せず保持されています。"
                        f"OBS を終了し、その内容を {norm_base} へ手動で上書きコピーして再起動してください。"
                    ),
                }
            )
            write_updater_state(updater_dir, updated)
            release_update_lock(updater_dir)
            return {"action": "recovery_failed", "backup_dir": backup_dir, "error": type(exc).__name__}

    updated = dict(state)
    updated.update(
        {
            "phase": "rollback_failed",
            "subphase": "failed",
            "error_code": "missing_backup_for_recovery",
            "error_message": "中断された更新トランザクションを検知しましたが、有効なバックアップが見つかりませんでした。",
            "backup_dir": backup_dir,
            "recovery_instructions": (
                "GitHub Releases から最新版の obs-widgets ZIP をダウンロードし、"
                f"{norm_base} へ手動展開してください（設定データは外部データ領域に保持されています）。"
            ),
        }
    )
    write_updater_state(updater_dir, updated)
    release_update_lock(updater_dir)
    return {"action": "recovery_failed_no_backup", "backup_dir": backup_dir}


# ---------------------------------------------------------------------------
# 事前準備（ダウンロード → 検証 → 容量検査 → 安全展開）
# ---------------------------------------------------------------------------


def prepare_update_staging(
    *,
    base_dir: str | os.PathLike[str] | None = None,
    data_dir: str | os.PathLike[str] | None = None,
    target_version: str | None = None,
    platform: str | None = None,
    opener: Any = None,
    ssl_context: ssl.SSLContext | None = None,
    ssl_info: dict[str, Any] | None = None,
    disk_usage_fn: Callable[[str], Any] = shutil.disk_usage,
    public_keys: Mapping[str, str] | None = None,
    signature_verifier: Callable[[bytes, bytes, bytes], bool] | None = None,
    progress_callback: Callable[[str, str], None] | None = None,
) -> dict[str, Any]:
    """リリース確認・SHA256SUMS/署名検証・容量検査・ZIP 取得・安全展開までを一括実行する。"""
    norm_base = _norm_abs(server_config.BASE_DIR if base_dir is None else base_dir)
    norm_data = _norm_abs(server_config.DATA_DIR if data_dir is None else data_dir)
    policy = ensure_self_update_enabled(norm_base)
    current_version = policy["current_version"]
    dirs = resolve_updater_dirs(norm_base, norm_data, platform=platform)

    def _emit(subphase: str, msg: str) -> None:
        if progress_callback is not None:
            progress_callback(subphase, msg)

    _emit("checking", "最新リリース情報を確認しています...")
    release = fetch_latest_release_info(
        current_version=current_version,
        base_dir=norm_base,
        target_version=target_version,
        platform=platform,
        opener=opener,
        ssl_context=ssl_context,
        ssl_info=ssl_info,
    )
    if not release.get("found"):
        raise UpdaterNotFoundError("更新可能な obs-widgets リリースが見つかりません。")

    to_version = str(release["latest_version"])
    ensure_upgrade_allowed(current_version, to_version)

    asset_name = str(release["asset_name"])
    asset_size = int(release.get("asset_size") or 0)
    current_size = compute_directory_size(norm_base)

    # Checkpoint 1: ダウンロード前ディスク容量検査
    check_disk_space_for_update(
        zip_size=asset_size,
        current_install_size=current_size,
        paths=(dirs["downloads_dir"], dirs["staging_dir"], dirs["backups_dir"], norm_base),
        disk_usage_fn=disk_usage_fn,
    )

    _emit("checking", "最新リリース情報と SHA256SUMS.txt を確認しています...")
    checksums_bytes = _read_url_bytes(
        release["checksums_url"],
        allowed_hosts=ALLOWED_DOWNLOAD_HOSTS,
        max_bytes=MAX_CHECKSUMS_BYTES,
        headers={"User-Agent": f"OBS-Widgets-Updater/{current_version}"},
        require_repo_download_path_on_github=True,
        timeout=HTTP_TIMEOUT_SEC,
        context_label=CHECKSUMS_ASSET_NAME,
        opener=opener,
        ssl_context=ssl_context,
        ssl_info=ssl_info,
    )

    # 第 1 層: SHA256SUMS.txt のパースより前に Ed25519 署名検証を実施する (Issue #232)
    active_keys = PINNED_RELEASE_PUBLIC_KEYS if public_keys is None else public_keys
    if not isinstance(active_keys, Mapping):
        raise UpdaterVerificationError(
            f"ピン留め公開鍵の設定形式が不正です。{SIGNATURE_RECOVERY_GUIDANCE}",
            code="public_key_invalid",
        )
    sig_bytes: bytes | None = None
    if active_keys:
        normalize_pinned_public_keys(active_keys)
        if not release.get("signature_url"):
            raise UpdaterVerificationError(
                f"署名検証が有効ですがリリースに {CHECKSUMS_SIG_ASSET_NAME} が含まれていません。{SIGNATURE_RECOVERY_GUIDANCE}",
                code="signature_missing",
            )
        try:
            sig_bytes = _read_url_bytes(
                release["signature_url"],
                allowed_hosts=ALLOWED_DOWNLOAD_HOSTS,
                max_bytes=MAX_SIGNATURE_BYTES,
                headers={"User-Agent": f"OBS-Widgets-Updater/{current_version}"},
                require_repo_download_path_on_github=True,
                timeout=HTTP_TIMEOUT_SEC,
                context_label=CHECKSUMS_SIG_ASSET_NAME,
                opener=opener,
                ssl_context=ssl_context,
                ssl_info=ssl_info,
            )
        except UpdaterNotFoundError as exc:
            raise UpdaterVerificationError(
                f"署名検証が有効ですが {CHECKSUMS_SIG_ASSET_NAME} が見つかりませんでした。{SIGNATURE_RECOVERY_GUIDANCE}",
                code="signature_missing",
            ) from exc
        except UpdaterSecurityError as exc:
            if exc.code == "response_too_large":
                raise UpdaterVerificationError(
                    f"{CHECKSUMS_SIG_ASSET_NAME} のサイズが上限 ({MAX_SIGNATURE_BYTES} bytes) を超えています。{SIGNATURE_RECOVERY_GUIDANCE}",
                    code="signature_invalid",
                ) from exc
            raise
    sig_result = verify_checksums_signature_if_configured(
        checksums_bytes,
        sig_bytes,
        public_keys=active_keys,
        verifier=signature_verifier,
    )

    try:
        checksums_text = checksums_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise UpdaterVerificationError("SHA256SUMS.txt の文字コードが不正です。", code="checksums_invalid") from exc
    checksums = parse_sha256sums(checksums_text)
    expected_sha256 = checksums.get(asset_name)
    if not expected_sha256:
        raise UpdaterVerificationError(
            f"{CHECKSUMS_ASSET_NAME} に {asset_name} のハッシュが記載されていません。",
            code="checksum_entry_missing",
        )

    _emit("downloading", f"v{to_version} の配布パッケージをダウンロードしています...")
    os.makedirs(dirs["downloads_dir"], exist_ok=True)
    zip_path = os.path.join(dirs["downloads_dir"], asset_name)
    actual_sha256 = download_and_verify_zip(
        release["download_url"],
        zip_path,
        expected_sha256,
        expected_size=asset_size if asset_size > 0 else None,
        opener=opener,
        ssl_context=ssl_context,
        ssl_info=ssl_info,
    )

    # Checkpoint 2: 展開前ディスク容量検査（実測 ZIP サイズ基準）
    actual_zip_size = os.path.getsize(zip_path)
    check_disk_space_for_update(
        zip_size=actual_zip_size,
        current_install_size=current_size,
        paths=(dirs["staging_dir"], dirs["backups_dir"], norm_base),
        disk_usage_fn=disk_usage_fn,
    )

    _emit("verifying", "SHA-256 検証が完了しました。展開・整合確認を行っています...")
    tx_id = f"{_timestamp_slug()}_{secrets.token_hex(4)}"
    tx_staging_dir = os.path.join(dirs["staging_dir"], f"v{to_version}_{tx_id}")
    try:
        staging_app_dir = safe_extract_release_zip(
            zip_path,
            tx_staging_dir,
            expected_version=to_version,
            requires_bundled_python=bool(release.get("requires_bundled_python")),
        )
    except Exception:
        try:
            _remove_tree_safe(tx_staging_dir)
        except OSError:
            pass
        raise
    finally:
        try:
            if os.path.lexists(zip_path):
                os.unlink(zip_path)
        except OSError:
            pass

    return {
        "tx_id": tx_id,
        "from_version": current_version,
        "to_version": to_version,
        "asset_name": asset_name,
        "sha256": actual_sha256,
        "signature_result": sig_result,
        "staging_dir": _norm_abs(tx_staging_dir),
        "staging_app_dir": _norm_abs(staging_app_dir),
        "requires_bundled_python": bool(release.get("requires_bundled_python")),
        "release": release,
        "dirs": dirs,
    }


# ---------------------------------------------------------------------------
# 外部デタッチヘルパー起動・ステータス集約
# ---------------------------------------------------------------------------


def _spawn_detached_helper(
    *,
    helper_py_path: str,
    helper_python_exe: str,
    job_file_path: str,
    temp_runtime_dir: str,
    log_path: str,
) -> subprocess.Popen[Any]:
    cmd = [helper_python_exe, helper_py_path, "--job-file", job_file_path]
    os.makedirs(os.path.dirname(os.path.abspath(log_path)), exist_ok=True)
    log_fh = open(log_path, "ab")
    try:
        kwargs: dict[str, Any] = {
            "cwd": temp_runtime_dir,
            "stdin": subprocess.DEVNULL,
            "stdout": log_fh,
            "stderr": log_fh,
            "close_fds": True,
        }
        if os.name == "nt":
            detached_flag = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            new_group_flag = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            no_window_flag = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            kwargs["creationflags"] = detached_flag | new_group_flag | no_window_flag
        else:
            kwargs["start_new_session"] = True
        return subprocess.Popen(cmd, **kwargs)
    finally:
        try:
            log_fh.close()
        except OSError:
            pass


def _prepare_temp_helper_runtime(
    base_dir: str,
    *,
    prefer_bundled_python: bool,
) -> tuple[str, str, str, str]:
    """`updater_apply.py`（Windows 同梱 Python 使用時は `python/` も）を `%TEMP%` へ複製する。"""
    temp_runtime_dir = tempfile.mkdtemp(prefix="obs_widgets_updater_rt_")
    src_helper = os.path.join(base_dir, "server", "updater_apply.py")
    if not os.path.isfile(src_helper):
        _remove_tree_safe(temp_runtime_dir)
        raise UpdaterError("更新ヘルパー (server/updater_apply.py) が見つかりません。", code="helper_missing")
    dst_helper = os.path.join(temp_runtime_dir, "updater_apply.py")
    shutil.copy2(src_helper, dst_helper)

    server_python_exe = sys.executable
    bundled_py = os.path.join(base_dir, "python", "pythonw.exe")
    if os.name == "nt" and prefer_bundled_python and os.path.isfile(bundled_py):
        server_python_exe = bundled_py

    helper_python_exe = server_python_exe
    if _is_within_dir(server_python_exe, base_dir):
        src_py_dir = os.path.join(base_dir, "python")
        dst_py_dir = os.path.join(temp_runtime_dir, "python")
        shutil.copytree(src_py_dir, dst_py_dir, symlinks=False)
        rel_exe = os.path.relpath(server_python_exe, src_py_dir)
        helper_python_exe = os.path.join(dst_py_dir, rel_exe)

    return temp_runtime_dir, dst_helper, helper_python_exe, server_python_exe


def _collect_server_env_passthrough() -> dict[str, str]:
    out: dict[str, str] = {}
    for key in ("OBS_WIDGETS_DATA_DIR", "OBS_WIDGETS_TLS_PORT", "OBS_WIDGETS_EXTENSIONS_DIR", "SSL_CERT_FILE"):
        val = os.environ.get(key)
        if val is not None and str(val).strip() != "":
            out[key] = str(val)
    return out


def prepare_and_launch_update(
    *,
    port: int,
    base_dir: str | os.PathLike[str] | None = None,
    data_dir: str | os.PathLike[str] | None = None,
    target_version: str | None = None,
    owner_pid: int | None = None,
    platform: str | None = None,
    opener: Any = None,
    ssl_context: ssl.SSLContext | None = None,
    ssl_info: dict[str, Any] | None = None,
    disk_usage_fn: Callable[[str], Any] = shutil.disk_usage,
    public_keys: Mapping[str, str] | None = None,
    signature_verifier: Callable[[bytes, bytes, bytes], bool] | None = None,
    spawn_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """事前準備・排他ロック・`state.json` 記録・外部デタッチヘルパー起動を一括実行する。"""
    norm_base = _norm_abs(server_config.BASE_DIR if base_dir is None else base_dir)
    norm_data = _norm_abs(server_config.DATA_DIR if data_dir is None else data_dir)
    dirs = resolve_updater_dirs(norm_base, norm_data, platform=platform)
    policy = ensure_self_update_enabled(norm_base)
    current_version = policy["current_version"]

    acquire_update_lock(dirs["updater_dir"], pid=os.getpid(), role="server", to_version=target_version or "")
    temp_runtime_dir = ""
    staging_dir = ""
    helper_spawned = False
    job_file_path = ""
    state_snapshot: dict[str, Any] | None = None
    state_snapshot_taken = False
    try:
        def _on_progress(subphase: str, message: str) -> None:
            with _UPDATER_LOCK:
                _PREPARING_PROGRESS[dirs["updater_dir"]] = {
                    "phase": "preparing",
                    "subphase": subphase,
                    "from_version": current_version,
                    "to_version": target_version or "",
                    "message": message,
                    "updated_at": _utc_now_iso(),
                }

        staged = prepare_update_staging(
            base_dir=norm_base,
            data_dir=norm_data,
            target_version=target_version,
            platform=platform,
            opener=opener,
            ssl_context=ssl_context,
            ssl_info=ssl_info,
            disk_usage_fn=disk_usage_fn,
            public_keys=public_keys,
            signature_verifier=signature_verifier,
            progress_callback=_on_progress,
        )
        staging_dir = staged["staging_dir"]
        to_version = staged["to_version"]
        tx_id = staged["tx_id"]

        temp_runtime_dir, dst_helper, helper_python_exe, server_python_exe = _prepare_temp_helper_runtime(
            norm_base,
            prefer_bundled_python=staged["requires_bundled_python"],
        )

        effective_owner_pid = owner_pid
        if effective_owner_pid is None:
            raw_owner = str(os.environ.get("OBS_WIDGETS_OWNER_PID") or "").strip()
            if raw_owner.isascii() and raw_owner.isdigit() and int(raw_owner) > 0:
                effective_owner_pid = int(raw_owner)

        job_file_path = os.path.join(dirs["updater_dir"], f"job_{tx_id}.json")
        job_payload = {
            "mode": "apply",
            "tx_id": tx_id,
            "from_version": current_version,
            "to_version": to_version,
            "install_dir": norm_base,
            "data_dir": norm_data,
            "updater_dir": dirs["updater_dir"],
            "backups_dir": dirs["backups_dir"],
            "staging_dir": staging_dir,
            "staging_app_dir": staged["staging_app_dir"],
            "temp_runtime_dir": temp_runtime_dir,
            "server_python_exe": server_python_exe,
            "port": int(port),
            "old_server_pid": os.getpid(),
            "owner_pid": effective_owner_pid,
            "env_passthrough": _collect_server_env_passthrough(),
            "lock_wait_timeout_sec": 15.0,
            "health_timeout_sec": 20.0,
            "max_backup_generations": MAX_BACKUP_GENERATIONS,
            "requires_bundled_python": staged["requires_bundled_python"],
            "sha256": staged["sha256"],
        }
        _atomic_write_json(job_file_path, job_payload, mode=0o600)

        state_snapshot = read_updater_state(dirs["updater_dir"])
        state_snapshot_taken = True
        write_updater_state(
            dirs["updater_dir"],
            {
                "phase": "applying",
                "subphase": "starting_helper",
                "tx_id": tx_id,
                "from_version": current_version,
                "to_version": to_version,
                "install_dir": norm_base,
                "staging_dir": staging_dir,
                "backup_dir": "",
                "port": int(port),
                "owner_pid": effective_owner_pid,
                "helper_pid": None,
                "started_at": _utc_now_iso(),
                "message": f"v{to_version} への適用・再起動を開始しています...",
            },
        )
        with _UPDATER_LOCK:
            _PREPARING_PROGRESS.pop(dirs["updater_dir"], None)

        helper_log_path = os.path.join(dirs["updater_dir"], "helper.log")
        spawner = _spawn_detached_helper if spawn_fn is None else spawn_fn
        proc = spawner(
            helper_py_path=dst_helper,
            helper_python_exe=helper_python_exe,
            job_file_path=job_file_path,
            temp_runtime_dir=temp_runtime_dir,
            log_path=helper_log_path,
        )
        helper_spawned = True
        helper_pid = getattr(proc, "pid", None)
        write_updater_state(
            dirs["updater_dir"],
            {
                "phase": "applying",
                "subphase": "waiting_lock",
                "tx_id": tx_id,
                "from_version": current_version,
                "to_version": to_version,
                "install_dir": norm_base,
                "staging_dir": staging_dir,
                "backup_dir": "",
                "port": int(port),
                "owner_pid": effective_owner_pid,
                "helper_pid": helper_pid,
                "started_at": _utc_now_iso(),
                "message": f"旧サーバーの停止待ち・v{to_version} への置き換えを実行中です...",
            },
        )
        return {
            "status": "accepted",
            "phase": "applying",
            "tx_id": tx_id,
            "from_version": current_version,
            "to_version": to_version,
            "helper_pid": helper_pid,
        }
    except Exception:
        with _UPDATER_LOCK:
            _PREPARING_PROGRESS.pop(dirs["updater_dir"], None)
        if not helper_spawned:
            # 事前準備・検証エラーでは既存の state.json (rolled_back / rollback_failed 等) を上書きしない (T2/T6)
            if staging_dir:
                try:
                    _remove_tree_safe(staging_dir)
                except OSError:
                    pass
            if temp_runtime_dir:
                try:
                    _remove_tree_safe(temp_runtime_dir)
                except OSError:
                    pass
            if state_snapshot_taken:
                _restore_state_snapshot(dirs["updater_dir"], state_snapshot)
            if job_file_path:
                try:
                    os.remove(job_file_path)
                except OSError:
                    pass
            release_update_lock(dirs["updater_dir"], expected_pid=os.getpid())
        raise
    finally:
        with _UPDATER_LOCK:
            _PREPARING_PROGRESS.pop(dirs["updater_dir"], None)


def prepare_and_launch_rollback(
    *,
    port: int,
    backup_id: str | None = None,
    base_dir: str | os.PathLike[str] | None = None,
    data_dir: str | os.PathLike[str] | None = None,
    owner_pid: int | None = None,
    platform: str | None = None,
    spawn_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """ローカルバックアップからの手動ロールバック用ヘルパーをデタッチ起動する。"""
    norm_base = _norm_abs(server_config.BASE_DIR if base_dir is None else base_dir)
    norm_data = _norm_abs(server_config.DATA_DIR if data_dir is None else data_dir)
    dirs = resolve_updater_dirs(norm_base, norm_data, platform=platform)
    policy = ensure_self_update_enabled(norm_base)
    current_version = policy["current_version"]

    backup = _resolve_backup_by_id(dirs["backups_dir"], backup_id)
    acquire_update_lock(dirs["updater_dir"], pid=os.getpid(), role="server", to_version=backup["from_version"])
    temp_runtime_dir = ""
    helper_spawned = False
    job_file_path = ""
    state_snapshot: dict[str, Any] | None = None
    state_snapshot_taken = False
    try:
        requires_bundled_python = (sys.platform == "win32" or platform == "win32") and os.path.isfile(
            os.path.join(norm_base, "python", "pythonw.exe")
        )
        temp_runtime_dir, dst_helper, helper_python_exe, server_python_exe = _prepare_temp_helper_runtime(
            norm_base,
            prefer_bundled_python=requires_bundled_python,
        )
        effective_owner_pid = owner_pid
        if effective_owner_pid is None:
            raw_owner = str(os.environ.get("OBS_WIDGETS_OWNER_PID") or "").strip()
            if raw_owner.isascii() and raw_owner.isdigit() and int(raw_owner) > 0:
                effective_owner_pid = int(raw_owner)

        tx_id = f"rb_{_timestamp_slug()}_{secrets.token_hex(4)}"
        job_file_path = os.path.join(dirs["updater_dir"], f"job_{tx_id}.json")
        job_payload = {
            "mode": "rollback",
            "tx_id": tx_id,
            "from_version": current_version,
            "to_version": backup["from_version"],
            "install_dir": norm_base,
            "data_dir": norm_data,
            "updater_dir": dirs["updater_dir"],
            "backups_dir": dirs["backups_dir"],
            "backup_dir": backup["path"],
            "backup_id": backup["backup_id"],
            "temp_runtime_dir": temp_runtime_dir,
            "server_python_exe": server_python_exe,
            "port": int(port),
            "old_server_pid": os.getpid(),
            "owner_pid": effective_owner_pid,
            "env_passthrough": _collect_server_env_passthrough(),
            "lock_wait_timeout_sec": 15.0,
            "health_timeout_sec": 20.0,
            "max_backup_generations": MAX_BACKUP_GENERATIONS,
            "requires_bundled_python": requires_bundled_python,
        }
        _atomic_write_json(job_file_path, job_payload, mode=0o600)

        state_snapshot = read_updater_state(dirs["updater_dir"])
        state_snapshot_taken = True
        write_updater_state(
            dirs["updater_dir"],
            {
                "phase": "applying",
                "subphase": "rolling_back",
                "tx_id": tx_id,
                "from_version": current_version,
                "to_version": backup["from_version"],
                "install_dir": norm_base,
                "backup_dir": backup["path"],
                "port": int(port),
                "owner_pid": effective_owner_pid,
                "helper_pid": None,
                "started_at": _utc_now_iso(),
                "message": f"バックアップ（v{backup['from_version']}）へロールバックしています...",
            },
        )
        helper_log_path = os.path.join(dirs["updater_dir"], "helper.log")
        spawner = _spawn_detached_helper if spawn_fn is None else spawn_fn
        proc = spawner(
            helper_py_path=dst_helper,
            helper_python_exe=helper_python_exe,
            job_file_path=job_file_path,
            temp_runtime_dir=temp_runtime_dir,
            log_path=helper_log_path,
        )
        helper_spawned = True
        helper_pid = getattr(proc, "pid", None)
        write_updater_state(
            dirs["updater_dir"],
            {
                "phase": "applying",
                "subphase": "rolling_back",
                "tx_id": tx_id,
                "from_version": current_version,
                "to_version": backup["from_version"],
                "install_dir": norm_base,
                "backup_dir": backup["path"],
                "port": int(port),
                "owner_pid": effective_owner_pid,
                "helper_pid": helper_pid,
                "started_at": _utc_now_iso(),
                "message": f"バックアップ（v{backup['from_version']}）への復元を実行中です...",
            },
        )
        return {
            "status": "accepted",
            "phase": "applying",
            "tx_id": tx_id,
            "from_version": current_version,
            "to_version": backup["from_version"],
            "backup_id": backup["backup_id"],
            "helper_pid": helper_pid,
        }
    except Exception:
        if not helper_spawned:
            if temp_runtime_dir:
                try:
                    _remove_tree_safe(temp_runtime_dir)
                except OSError:
                    pass
            if state_snapshot_taken:
                _restore_state_snapshot(dirs["updater_dir"], state_snapshot)
            if job_file_path:
                try:
                    os.remove(job_file_path)
                except OSError:
                    pass
            release_update_lock(dirs["updater_dir"], expected_pid=os.getpid())
        raise


def get_updater_status(
    *,
    base_dir: str | os.PathLike[str] | None = None,
    data_dir: str | os.PathLike[str] | None = None,
    check_remote: bool = False,
    force_refresh: bool = False,
    platform: str | None = None,
    opener: Any = None,
    ssl_context: ssl.SSLContext | None = None,
    ssl_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """管理画面向けのアップデーター現在状態（＋任意で最新リリース確認）を返す。"""
    norm_base = _norm_abs(server_config.BASE_DIR if base_dir is None else base_dir)
    norm_data = _norm_abs(server_config.DATA_DIR if data_dir is None else data_dir)
    policy = get_self_update_policy(norm_base)
    dirs = resolve_updater_dirs(norm_base, norm_data, platform=platform)
    target_platform = sys.platform if platform is None else str(platform)

    state = read_updater_state(dirs["updater_dir"])
    with _UPDATER_LOCK:
        prep_overlay = _PREPARING_PROGRESS.get(dirs["updater_dir"])
        if prep_overlay is not None:
            state = dict(prep_overlay)
    corrupt_notice = get_corrupt_state_notice(dirs["updater_dir"])
    backups = list_valid_backups(dirs["backups_dir"])
    busy = is_update_lock_active(dirs["updater_dir"])

    release_info: dict[str, Any] | None = None
    check_error: dict[str, Any] | None = None
    if check_remote and policy["self_update_supported"]:
        cache_key = (norm_base, policy["current_version"], target_platform)
        now_mono = time.monotonic()
        cached: dict[str, Any] | None = None
        if not force_refresh:
            with _UPDATER_LOCK:
                entry = _RELEASE_CHECK_CACHE.get(cache_key)
                if entry is not None and now_mono < entry[0]:
                    cached = dict(entry[1])
        if cached is not None:
            release_info = cached
        else:
            try:
                release_info = fetch_latest_release_info(
                    current_version=policy["current_version"],
                    base_dir=norm_base,
                    platform=platform,
                    opener=opener,
                    ssl_context=ssl_context,
                    ssl_info=ssl_info,
                )
                with _UPDATER_LOCK:
                    _RELEASE_CHECK_CACHE[cache_key] = (
                        time.monotonic() + RELEASE_CHECK_CACHE_TTL_SEC,
                        dict(release_info),
                    )
            except UpdaterError as exc:
                # エラー応答はキャッシュしない (T6 / ST-1)
                check_error = exc.to_dict()

    public_backups = [
        {
            "backup_id": b["backup_id"],
            "from_version": b["from_version"],
            "to_version": b["to_version"],
            "created_at": b["created_at"],
            "config_snapshot_count": b["config_snapshot_count"],
        }
        for b in backups
    ]

    public_state = None
    if isinstance(state, dict):
        public_state = {
            "phase": str(state.get("phase") or ""),
            "subphase": str(state.get("subphase") or ""),
            "from_version": str(state.get("from_version") or ""),
            "to_version": str(state.get("to_version") or ""),
            "message": str(state.get("message") or ""),
            "error_code": str(state.get("error_code") or ""),
            "error_message": str(state.get("error_message") or ""),
            "rollback_error": str(state.get("rollback_error") or ""),
            "transient": bool(state.get("transient", False)),
            "backup_dir": str(state.get("backup_dir") or ""),
            "recovery_instructions": str(state.get("recovery_instructions") or ""),
            "launcher_changed": bool(state.get("launcher_changed", False)),
            "endroll_recopy_notice": bool(state.get("endroll_recopy_notice", False)),
            "note": str(state.get("note") or ""),
            "updated_at": str(state.get("updated_at") or ""),
            "completed_at": str(state.get("completed_at") or ""),
        }

    return {
        "status": "ok",
        "local_only": False,
        "current_version": policy["current_version"],
        "install_mode": policy["install_mode"],
        "self_update_supported": policy["self_update_supported"],
        "self_update_disabled_reason": policy["self_update_disabled_reason"],
        "disabled_message": policy["disabled_message"],
        "busy": busy,
        "can_apply": bool(policy["self_update_supported"] and not busy),
        "can_rollback": bool(policy["self_update_supported"] and not busy and len(public_backups) > 0),
        "release": release_info,
        "check_error": check_error,
        "last_state": public_state,
        "corrupt_state_warning": corrupt_notice,
        "backups": public_backups,
        "max_backup_generations": MAX_BACKUP_GENERATIONS,
        "signature_verification_enabled": bool(PINNED_RELEASE_PUBLIC_KEYS),
        "endroll_recopy_notice_text": ENDROLL_RECOPY_NOTICE,
        "launcher_reload_notice_text": LAUNCHER_RELOAD_NOTICE,
    }

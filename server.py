#!/usr/bin/env python3
"""
OBS Widgets 統合ローカルWebサーバー エントリポイント
実体ロジックは `server/` パッケージ配下の各モジュールに分割されています:
- server/config.py       : 設定・定数・twitch_config.json 管理
- server/twitch_api.py   : Twitch OAuth・Helix API・EventSub 登録
- server/translator.py   : 外国語→日本語翻訳 (不在時は翻訳エンドポイントのみ縮退)
- server/subtitle_lang.py : 音声認識字幕ちゃん連動ステート (不在時は字幕言語エンドポイントのみ縮退)
- server/voicevox.py     : ローカル VOICEVOX Engine 連携
- server/youtube_chat.py : YouTube Live チャット直接取得マネージャー
- server/youtube_live_api.py : YouTube Live 枠作成・既存ストリーム選択・Google OAuth 2.0 管理 (不在時は枠作成エンドポイントのみ縮退)
- server/obs_ws.py       : 最小 OBS WebSocket (v5) クライアント
- server/event_log.py    : サーバー常設イベントログ
- server/feed_log.py     : コメント・アラート履歴の記録 (UC-09)
- server/pngtuber_audio.py : PNGTuber 用 OBS 音声レベル計測・設定管理
- server/extensions.py   : 拡張ディレクトリ機構 (OBS_WIDGETS_EXTENSIONS_DIR / extensions/)
- server/handler.py      : HTTP リクエストハンドラ (UnifiedWidgetHandler)。
  拡張側 (extensions/server_modules/) の任意モジュール (launcher / browser_refresh /
  display_recapture / controller_status / avatar_layouts / cubase_bridge) および
  pngtuber_audio は任意で、不在の構成 (配布用) では関連 API が無効になる
"""

import ctypes
import errno
import ntpath
import os
import posixpath
import signal
import socket
import ssl
import subprocess
import sys
import time
import threading
from http.server import ThreadingHTTPServer

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_ENV_DATA_DIR = "OBS_WIDGETS_DATA_DIR"
_APP_DATA_DIR_NAME = "OBS_Widgets"
_PACKAGE_MARKER_FILENAME = ".obs-widgets-package.json"
_SERVER_LOG_MAX_BYTES = 5 * 1024 * 1024
_WSAEADDRINUSE = 10048
_WSAEACCES = 10013
_WIN_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_WIN_SYNCHRONIZE = 0x00100000
_WIN_STILL_ACTIVE = 259
_WIN_ERROR_ACCESS_DENIED = 5
_WIN_WAIT_OBJECT_0 = 0x00000000
_WIN_WAIT_TIMEOUT = 0x00000102
_WIN32_KERNEL32 = None
_WIN32_KERNEL32_LOCK = threading.Lock()


def _ensure_base_dir_in_sys_path(base_dir=None, sys_path=None):
    """Embeddable Python (._pth 未編集) でも server/ を import できるよう BASE_DIR を補完する (Issue #156)。"""
    target = _SCRIPT_DIR if base_dir is None else os.path.abspath(base_dir)
    paths = sys.path if sys_path is None else sys_path
    try:
        norm_target = os.path.normcase(os.path.abspath(target))
    except OSError:
        norm_target = target
    for entry in paths:
        if not entry:
            continue
        try:
            if os.path.normcase(os.path.abspath(entry)) == norm_target:
                return False
        except OSError:
            if entry == target:
                return False
    paths.insert(0, target)
    return True


class _NullTextStream:
    """ログファイル・devnull ともに開けない場合の最終フォールバックストリーム。"""

    encoding = "utf-8"

    def write(self, s):
        return len(s) if isinstance(s, str) else 0

    def writelines(self, lines):
        for line in lines:
            self.write(line)

    def flush(self):
        return None

    def close(self):
        return None

    def isatty(self):
        return False

    def writable(self):
        return True


class _SafeTextStream:
    """書込・flush 時の OSError でサーバー起動やリクエスト処理を止めないログストリームラッパー。"""

    def __init__(self, stream, path=None):
        self._stream = stream
        self.name = path or getattr(stream, "name", "<log>")
        self.encoding = getattr(stream, "encoding", "utf-8")

    def write(self, s):
        try:
            return self._stream.write(s)
        except OSError:
            return 0

    def writelines(self, lines):
        try:
            self._stream.writelines(lines)
        except OSError:
            return None

    def flush(self):
        try:
            self._stream.flush()
        except OSError:
            return None

    def close(self):
        try:
            self._stream.close()
        except OSError:
            return None

    def isatty(self):
        return False

    def writable(self):
        return True


def _resolve_server_log_dir(base_dir=None, environ=None, *, platform=None):
    """server/config.py の resolve_data_dir と同一の規則で data/logs パスを解決する (Issue #231)。"""
    root = _SCRIPT_DIR if base_dir is None else os.fspath(base_dir)
    use_host_home_fallback = environ is None
    env = os.environ if environ is None else environ
    target_platform = sys.platform if platform is None else str(platform)
    is_win = target_platform == "win32"
    path_mod = ntpath if is_win else posixpath

    raw = env.get(_ENV_DATA_DIR)
    if raw is not None:
        stripped = str(raw).strip()
        if stripped:
            if stripped == "~" or stripped.startswith("~/") or (is_win and stripped.startswith("~\\")):
                home_key = "USERPROFILE" if is_win else "HOME"
                home_val = str(env.get(home_key) or "").strip()
                if home_val and path_mod.isabs(home_val):
                    expanded = home_val if stripped == "~" else path_mod.join(home_val, stripped[2:])
                else:
                    expanded = os.path.expanduser(stripped)
            else:
                expanded = os.path.expanduser(stripped)
            if path_mod.isabs(expanded):
                data_dir = path_mod.normpath(expanded)
            else:
                data_dir = path_mod.normpath(path_mod.join(root, expanded))
            return path_mod.join(data_dir, "logs")

    # .git (ディレクトリまたは submodule ファイル) 存在時は開発環境として <root>/data
    if os.path.lexists(os.path.join(root, ".git")):
        return path_mod.join(path_mod.normpath(path_mod.join(root, "data")), "logs")

    # パッケージマーカー積極判定 (通常ファイルかつ非 symlink)
    marker_path = os.path.join(root, _PACKAGE_MARKER_FILENAME)
    try:
        is_packaged = (not os.path.islink(marker_path)) and os.path.isfile(marker_path)
    except OSError:
        is_packaged = False

    if is_packaged:
        if target_platform == "win32":
            appdata = str(env.get("APPDATA") or "").strip()
            if appdata and ntpath.isabs(appdata):
                data_dir = ntpath.normpath(ntpath.join(appdata, _APP_DATA_DIR_NAME, "data"))
                return ntpath.join(data_dir, "logs")
            profile = str(env.get("USERPROFILE") or "").strip()
            if profile and ntpath.isabs(profile):
                data_dir = ntpath.normpath(
                    ntpath.join(profile, "AppData", "Roaming", _APP_DATA_DIR_NAME, "data")
                )
                return ntpath.join(data_dir, "logs")
            if use_host_home_fallback and sys.platform == "win32":
                home = os.path.expanduser("~")
                if home and ntpath.isabs(home):
                    data_dir = ntpath.normpath(
                        ntpath.join(home, "AppData", "Roaming", _APP_DATA_DIR_NAME, "data")
                    )
                    return ntpath.join(data_dir, "logs")
        elif target_platform == "darwin":
            home = str(env.get("HOME") or "").strip()
            if not (home and posixpath.isabs(home)) and use_host_home_fallback and os.name == "posix":
                cand = os.path.expanduser("~")
                if cand and posixpath.isabs(cand):
                    home = cand
            if home and posixpath.isabs(home):
                data_dir = posixpath.normpath(
                    posixpath.join(home, "Library", "Application Support", _APP_DATA_DIR_NAME, "data")
                )
                return posixpath.join(data_dir, "logs")
        else:
            xdg = str(env.get("XDG_DATA_HOME") or "").strip()
            if xdg and posixpath.isabs(xdg):
                data_dir = posixpath.normpath(posixpath.join(xdg, _APP_DATA_DIR_NAME, "data"))
                return posixpath.join(data_dir, "logs")
            home = str(env.get("HOME") or "").strip()
            if not (home and posixpath.isabs(home)) and use_host_home_fallback and os.name == "posix":
                cand = os.path.expanduser("~")
                if cand and posixpath.isabs(cand):
                    home = cand
            if home and posixpath.isabs(home):
                data_dir = posixpath.normpath(
                    posixpath.join(home, ".local", "share", _APP_DATA_DIR_NAME, "data")
                )
                return posixpath.join(data_dir, "logs")

    return path_mod.join(path_mod.normpath(path_mod.join(root, "data")), "logs")


def _rotate_log_file_if_needed(log_path, max_bytes=_SERVER_LOG_MAX_BYTES):
    """起動時にログファイルが上限サイズ以上なら 1 世代ローテーションする (Issue #156)。

    ローテーションに失敗した場合（別プロセスによるロック等）は例外を送出せず False を返し、
    呼び出し元がそのまま追記モードで継続できるようにする。
    """
    if not max_bytes or max_bytes <= 0:
        return False
    try:
        if os.path.getsize(log_path) < max_bytes:
            return False
    except OSError:
        return False
    backup_path = f"{log_path}.1"
    try:
        os.replace(log_path, backup_path)
        return True
    except OSError:
        return False


def _redirect_stdio_if_needed(log_dir=None, filename="server.log", max_bytes=_SERVER_LOG_MAX_BYTES):
    """pythonw.exe 等で stdout/stderr が None の場合に data/logs 配下へリダイレクトする (Issue #156)。

    stdout・stderr がともに有効な場合は何もしない（Mac/Linux やコンソール起動の既存挙動を維持）。
    起動時にログファイルが max_bytes (既定 5MB) 以上であれば 1 世代ローテーション (.1) を行う。
    ローテーション失敗時は追記で継続し、ログファイルの作成・オープン自体に失敗しても
    os.devnull または無害シンクへフォールバックして起動を止めない。
    """
    need_stdout = sys.stdout is None
    need_stderr = sys.stderr is None
    if not need_stdout and not need_stderr:
        return None

    target_log_dir = _resolve_server_log_dir() if log_dir is None else log_dir
    log_path = os.path.join(target_log_dir, filename)
    stream = None
    try:
        os.makedirs(target_log_dir, exist_ok=True)
        _rotate_log_file_if_needed(log_path, max_bytes=max_bytes)
        raw_stream = open(log_path, "a", encoding="utf-8", errors="replace", buffering=1)
        stream = _SafeTextStream(raw_stream, path=log_path)
    except Exception:
        try:
            devnull_stream = open(os.devnull, "w", encoding="utf-8", errors="replace")
            stream = _SafeTextStream(devnull_stream, path=os.devnull)
        except Exception:
            stream = _NullTextStream()

    if need_stdout:
        sys.stdout = stream
    if need_stderr:
        sys.stderr = stream
    return stream


# OBS (obs_mothership.lua の os.execute) から子プロセスとして起動された際、
# OBS本体の開いているソケット (port 4455 等) のファイルディスクリプタを継承してしまい
# OBS再起動時やiPadからのWebSocket接続時にポート競合を起こすのを防ぐため、
# POSIX 環境では標準入出力(0,1,2)以外の継承FDを起動直後にすべてクローズする。
if os.name == "posix":
    try:
        os.closerange(3, 4096)
    except Exception:
        pass

_ensure_base_dir_in_sys_path()
_redirect_stdio_if_needed()

try:
    from server.config import (
        PORT,
        BASE_DIR,
        DATA_DIR,
        TLS_PORT,
        TLS_CERT_FILE,
        TLS_KEY_FILE,
        SSL_CONTEXT_INFO,
        ensure_tls_certs_migrated,
        migrate_env_local_to_config,
        _apply_category_preset_overrides,
    )
except ValueError as e:
    print(f"[config] 起動エラー: {e}", file=sys.stderr, flush=True)
    sys.exit(1)
from server.handler import UnifiedWidgetHandler, start_optional_modules, stop_optional_modules

try:
    from server.pngtuber_audio import stop_pngtuber_audio as _stop_pngtuber_audio
except ImportError:
    _stop_pngtuber_audio = None

try:
    from server.cubase_bridge import stop_cubase_bridge as _stop_cubase_bridge
except ImportError:
    _stop_cubase_bridge = None


def _stop_optional_modules():
    try:
        stop_optional_modules()
    except Exception:
        pass
    if _stop_pngtuber_audio is not None:
        try:
            _stop_pngtuber_audio()
        except Exception:
            pass
    if _stop_cubase_bridge is not None:
        try:
            _stop_cubase_bridge()
        except Exception:
            pass


class PortInUseError(RuntimeError):
    """指定ポートがすでに別プロセスに使用されていることを示す起動エラー (Issue #156)。"""

    def __init__(self, port, host, original_error):
        self.port = port
        self.host = host
        self.original_error = original_error
        super().__init__(
            f"ポート {port} ({host}) はすでに使用されています。"
            f"OBS_Widgets サーバーが二重起動していないか確認するか、"
            f"環境変数 OBS_WIDGETS_PORT で別ポートを指定してください: {original_error}"
        )


def _is_addr_in_use_error(exc):
    """OSError がポート使用中（アドレス競合）を示すか判定する（POSIX / Windows 両対応）。"""
    if not isinstance(exc, OSError):
        return False
    err_no = getattr(exc, "errno", None)
    win_err = getattr(exc, "winerror", None)
    if err_no == errno.EADDRINUSE:
        return True
    if os.name == "nt":
        if win_err in (_WSAEADDRINUSE, _WSAEACCES):
            return True
        if err_no in (_WSAEADDRINUSE, _WSAEACCES):
            return True
        wsa_in_use = getattr(errno, "WSAEADDRINUSE", None)
        wsa_acces = getattr(errno, "WSAEACCES", None)
        if err_no is not None and err_no in (wsa_in_use, wsa_acces):
            return True
    return False


class ResilientThreadingHTTPServer(ThreadingHTTPServer):
    """IPv4 (0.0.0.0) のフォールバック用マルチスレッドHTTPサーバー"""
    # POSIX では TIME_WAIT からの即時再バインド用に SO_REUSEADDR を有効にする。
    # Windows では SO_REUSEADDR が別プロセスによる二重バインドを許してしまうため
    # 無効化し、server_bind() で SO_EXCLUSIVEADDRUSE を設定する (Issue #156)。
    allow_reuse_address = (os.name != "nt")
    daemon_threads = True

    # 同時処理数の上限 (Issue #95)。半開き接続などによるスレッド占有で
    # 正規のリクエストまで塞がれるのを防ぐ。上限超過の接続はキューに
    # 溜めず、その場で閉じて切り捨てる。
    MAX_CONCURRENT_REQUESTS = 32
    TLS_HANDSHAKE_TIMEOUT_SEC = 10.0

    def __init__(self, *args, **kwargs):
        self._request_slots = threading.Semaphore(self.MAX_CONCURRENT_REQUESTS)
        self._slot_metrics_lock = threading.Lock()
        self._http_slots_active = 0
        self._http_slots_rejected = 0
        super().__init__(*args, **kwargs)

    def get_http_slot_metrics(self):
        lock = getattr(self, "_slot_metrics_lock", None)
        if lock is None:
            return {"active": 0, "limit": self.MAX_CONCURRENT_REQUESTS, "rejected": 0}
        with lock:
            return {
                "active": self._http_slots_active,
                "limit": self.MAX_CONCURRENT_REQUESTS,
                "rejected": self._http_slots_rejected,
            }

    def server_bind(self):
        if os.name == "nt":
            self.allow_reuse_address = False
            excl_opt = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
            if excl_opt is not None:
                try:
                    self.socket.setsockopt(socket.SOL_SOCKET, excl_opt, 1)
                except OSError:
                    pass
        super().server_bind()

    def process_request(self, request, client_address):
        lock = getattr(self, "_slot_metrics_lock", None)
        if not self._request_slots.acquire(blocking=False):
            if lock is not None:
                with lock:
                    self._http_slots_rejected += 1
            self.shutdown_request(request)
            return
        if lock is not None:
            with lock:
                self._http_slots_active += 1
        try:
            super().process_request(request, client_address)
        except Exception:
            if lock is not None:
                with lock:
                    self._http_slots_active = max(0, self._http_slots_active - 1)
            self._request_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            if isinstance(request, ssl.SSLSocket):
                try:
                    prev_timeout = request.gettimeout()
                    request.settimeout(self.TLS_HANDSHAKE_TIMEOUT_SEC)
                except OSError:
                    self.shutdown_request(request)
                    return
                try:
                    request.do_handshake()
                except (ssl.SSLError, TimeoutError, OSError):
                    self.shutdown_request(request)
                    return
                finally:
                    try:
                        request.settimeout(prev_timeout)
                    except OSError:
                        pass
            super().process_request_thread(request, client_address)
        finally:
            lock = getattr(self, "_slot_metrics_lock", None)
            if lock is not None:
                with lock:
                    self._http_slots_active = max(0, self._http_slots_active - 1)
            self._request_slots.release()


class DualStackThreadingHTTPServer(ResilientThreadingHTTPServer):
    """
    IPv6 (::) と IPv4 (0.0.0.0) の両方を単一ソケットで待ち受けるデュアルスタックサーバー (tcp46)。
    iPad Safari からの IPv4 直指定 (192.168.x.x)、IPv6 通信、および .local (Bonjour/mDNS) の
    すべてのアクセス方式に確実に応答する。
    """
    address_family = socket.AF_INET6

    def server_bind(self):
        try:
            self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        except Exception:
            pass
        super().server_bind()


class LoopbackV6ThreadingHTTPServer(ResilientThreadingHTTPServer):
    """IPv6 ループバック (::1) 専用のサーバー (Issue #117)。

    V6ONLY=1 で IPv4 マッピングを受け付けないため、127.0.0.1 側の
    リスナーと役割が重ならない純粋な ::1 専用になる。
    """
    address_family = socket.AF_INET6

    def server_bind(self):
        try:
            self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        except Exception:
            pass
        super().server_bind()


def _create_server_on_port(port, *, retries=5, retry_interval=0.5):
    """指定ポートでサーバーを生成する。

    DualStack (tcp46) を基本とし、IPv6 自体が使えない環境でのみ IPv4 (tcp4) へ
    フォールバックする。アドレス使用中の場合はフォールバックしない
    （先行プロセスが片方のアドレスファミリを掴んでいても、もう片方で
    双子サーバーを起動してしまうのを防ぐ）。使用中はしばらく待って
    リトライし、最終的にエラーとして呼び出し元へ返す。
    """
    last_err = None
    attempts = max(1, int(retries))
    for attempt in range(attempts):
        # 1. Dual-Stack (IPv6 + IPv4 両対応) でバインド試行
        try:
            return DualStackThreadingHTTPServer(("::", port), UnifiedWidgetHandler)
        except OSError as e:
            last_err = e
            if _is_addr_in_use_error(e):
                # 使用中はフォールバックせずリトライ（双子防止）
                if attempt < attempts - 1:
                    time.sleep(retry_interval)
                    continue
                break
            # 2. IPv6 自体が使えない環境の場合は IPv4 でバインド試行
            try:
                return ResilientThreadingHTTPServer(("0.0.0.0", port), UnifiedWidgetHandler)
            except OSError as e2:
                last_err = e2
                if _is_addr_in_use_error(e2) and attempt < attempts - 1:
                    time.sleep(retry_interval)
                    continue
                break
    raise last_err


def _create_loopback_server(host, port, *, retries=5, retry_interval=0.5):
    """ループバックアドレス (127.0.0.1 / ::1) 専用のサーバーを生成する (Issue #117)。

    使用中の場合は双子サーバー防止のためフォールバックせずリトライし、
    最終的にエラーとして呼び出し元へ返す (_create_server_on_port と同じ方針)。
    """
    server_class = (
        LoopbackV6ThreadingHTTPServer if ":" in host else ResilientThreadingHTTPServer
    )
    last_err = None
    attempts = max(1, int(retries))
    for attempt in range(attempts):
        try:
            return server_class((host, port), UnifiedWidgetHandler)
        except OSError as e:
            last_err = e
            if _is_addr_in_use_error(e) and attempt < attempts - 1:
                time.sleep(retry_interval)
                continue
            raise
    raise last_err


def _start_http_loopback_servers():
    """HTTP リスナーをループバック限定で起動する (Issue #94 フェーズ4 / #117 / #156)。

    平文 HTTP はローカル環境の中に閉じ、LAN を渡る通信は TLS (8443) に寄せる。
    127.0.0.1 と ::1 の2本立てとし、片方が使えない環境 (IPv6 無効など) でも
    残った方で継続する。ただしポート使用中 (EADDRINUSE / WSAEADDRINUSE / WSAEACCES)
    を検出した場合は二重起動防止のため既に確保したリスナーも閉じて PortInUseError を送出する。
    両方とも生成できなければ例外として起動を止める。
    """
    servers = []
    errors = []
    for host in ("127.0.0.1", "::1"):
        try:
            servers.append(_create_loopback_server(host, PORT))
        except OSError as e:
            if _is_addr_in_use_error(e):
                for srv in servers:
                    try:
                        srv.server_close()
                    except Exception:
                        pass
                raise PortInUseError(PORT, host, e) from e
            errors.append((host, e))
        except Exception as e:
            errors.append((host, e))
    if not servers:
        detail = "; ".join(f"{host}: {err}" for host, err in errors)
        raise RuntimeError(f"HTTP loopback listeners failed: {detail}")
    for host, err in errors:
        print(f"[HTTP] loopback listener on {host}:{PORT} failed: {err}", flush=True)
    for srv in servers[1:]:
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
    for srv in servers:
        host = srv.server_address[0]
        print(f"Unified Server running on {host} port {PORT} (loopback only)", flush=True)
    return servers


def _start_tls_server_if_configured():
    """TLS リスナーを追加起動する (Issue #94 フェーズ1 / #113)。

    証明書と秘密鍵 (certs/tls-cert.pem, certs/tls-key.pem) の両方が置かれて
    いる場合のみ、HTTPS リスナーを別スレッドで起動して返す。ファイルが
    無ければ何もせず None を返すため、証明書が無い環境では従来通りの
    HTTP のみの動作になる。読み込みやバインドに失敗した場合も、移行期間中
    の可用性を優先してエラーを表示した上で HTTP のみで継続する
    (HTTP を閉じるかどうかは #94 フェーズ4で判断する)。
    """
    ensure_tls_certs_migrated()
    if not (os.path.isfile(TLS_CERT_FILE) and os.path.isfile(TLS_KEY_FILE)):
        return None
    httpd_tls = None
    try:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(TLS_CERT_FILE, TLS_KEY_FILE)
        httpd_tls = _create_server_on_port(TLS_PORT)
        httpd_tls.socket = context.wrap_socket(
            httpd_tls.socket, server_side=True, do_handshake_on_connect=False
        )
        # TLS リスナーであることを明示する（Host / Origin 検証で使用）
        httpd_tls.is_tls_server = True
    except Exception as e:
        print(f"[TLS] HTTPS listener on port {TLS_PORT} failed to start: {e}", flush=True)
        if httpd_tls is not None:
            try:
                httpd_tls.server_close()
            except Exception:
                pass
        return None
    thread = threading.Thread(target=httpd_tls.serve_forever, daemon=True)
    thread.start()
    print(f"Unified Server (HTTPS) running on port {TLS_PORT}", flush=True)
    return httpd_tls


def _get_win32_kernel32():
    """Windows の kernel32.dll ハンドルを初期化して返す（64bit HANDLE 向けに型定義済み）。"""
    global _WIN32_KERNEL32
    with _WIN32_KERNEL32_LOCK:
        if _WIN32_KERNEL32 is not None:
            return _WIN32_KERNEL32
        win_dll = getattr(ctypes, "WinDLL", None)
        if win_dll is None:
            return None
        k32 = win_dll("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
        k32.GetExitCodeProcess.restype = ctypes.c_int
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.CloseHandle.restype = ctypes.c_int
        if hasattr(k32, "QueryFullProcessImageNameW"):
            k32.QueryFullProcessImageNameW.argtypes = [
                ctypes.c_void_p,
                ctypes.c_uint32,
                ctypes.c_wchar_p,
                ctypes.POINTER(ctypes.c_uint32),
            ]
            k32.QueryFullProcessImageNameW.restype = ctypes.c_int
        if hasattr(k32, "WaitForSingleObject"):
            k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
            k32.WaitForSingleObject.restype = ctypes.c_uint32
        _WIN32_KERNEL32 = k32
        return _WIN32_KERNEL32


def _is_process_alive_posix(pid):
    """POSIX でのプロセス生存確認（既存動作を維持）。"""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def _is_process_alive_windows(pid, *, kernel32=None, get_last_error=None):
    """Windows で ctypes (OpenProcess + GetExitCodeProcess) によりプロセス生存確認を行う (Issue #156)。

    os.kill(pid, 0) は Windows で生存確認にならずシグナル送出・例外の原因となるため使用しない。
    ERROR_ACCESS_DENIED (5) は対象プロセスが実在する（特権プロセス等）ことを意味するため True を返す。
    """
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    k32 = _get_win32_kernel32() if kernel32 is None else kernel32
    if k32 is None:
        return False
    last_err_fn = ctypes.get_last_error if get_last_error is None else get_last_error
    handle = k32.OpenProcess(_WIN_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return last_err_fn() == _WIN_ERROR_ACCESS_DENIED
    try:
        exit_code = ctypes.c_uint32(0)
        ok = k32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
        if not ok:
            return last_err_fn() == _WIN_ERROR_ACCESS_DENIED
        return exit_code.value == _WIN_STILL_ACTIVE
    finally:
        try:
            k32.CloseHandle(handle)
        except Exception:
            pass


def _is_process_alive(pid):
    """OS に応じた方法で指定 PID のプロセス生存を確認する。"""
    if os.name == "nt":
        return _is_process_alive_windows(pid)
    return _is_process_alive_posix(pid)


def _process_name_posix(pid):
    """ps でプロセス名を引く。引けない場合は空文字（判定をスキップする）"""
    try:
        out = subprocess.run(
            ["ps", "-p", str(pid), "-o", "comm="],
            capture_output=True, text=True, timeout=5,
        )
        return out.stdout.strip()
    except Exception:
        return ""


def _process_name_windows(pid, *, kernel32=None):
    """QueryFullProcessImageNameW でプロセス実行パスを引く。引けない場合は空文字。"""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return ""
    k32 = _get_win32_kernel32() if kernel32 is None else kernel32
    if k32 is None or not hasattr(k32, "QueryFullProcessImageNameW"):
        return ""
    handle = k32.OpenProcess(_WIN_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        buf_len = ctypes.c_uint32(1024)
        buf = ctypes.create_unicode_buffer(buf_len.value)
        ok = k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(buf_len))
        if ok:
            return buf.value.strip()
        return ""
    except Exception:
        return ""
    finally:
        try:
            k32.CloseHandle(handle)
        except Exception:
            pass


def _process_name(pid):
    """OS に応じた方法でプロセス名（Windows は実行ファイルパス）を引く。"""
    if os.name == "nt":
        return _process_name_windows(pid)
    return _process_name_posix(pid)


def _parse_owner_pid(raw_value):
    """OBS_WIDGETS_OWNER_PID の環境変数値を正の整数 PID として検証する。"""
    cleaned = str(raw_value or "").strip()
    if cleaned.isascii() and cleaned.isdigit():
        pid = int(cleaned)
        if pid > 0:
            return pid
    return None


def _wait_owner_exit_windows(
    owner_pid, *, poll_interval=2.0, cleanup_event=None, kernel32=None
):
    """Windows で SYNCHRONIZE ハンドルを保持し WaitForSingleObject で終了を待機する (Issue #156)。

    ハンドルを保持している間は OS による PID 再利用が抑止され、オーナー終了を即座に検知できる。
    戻り値:
      - True : オーナープロセスの終了を検知した
      - False: cleanup_event が立ち、サーバー側が先に停止したため監視を中断した
      - None : ハンドル取得または待機に失敗した（呼び出し元でポーリング方式へフォールバック）
    """
    if not isinstance(owner_pid, int) or isinstance(owner_pid, bool) or owner_pid <= 0:
        return None
    k32 = _get_win32_kernel32() if kernel32 is None else kernel32
    if k32 is None or not hasattr(k32, "WaitForSingleObject"):
        return None
    handle = k32.OpenProcess(_WIN_SYNCHRONIZE, False, owner_pid)
    if not handle:
        return None
    timeout_ms = max(0, int(poll_interval * 1000))
    try:
        while True:
            if cleanup_event is not None and cleanup_event.is_set():
                return False
            res = k32.WaitForSingleObject(handle, timeout_ms)
            if res == _WIN_WAIT_OBJECT_0:
                return True
            if res == _WIN_WAIT_TIMEOUT:
                continue
            return None
    except Exception:
        return None
    finally:
        try:
            k32.CloseHandle(handle)
        except Exception:
            pass


def _make_shutdown_requester(httpd):
    """httpd.shutdown() を高々 1 回だけ実行する冪等な停止コールバックを生成する (Issue #156)。"""
    shutdown_lock = threading.Lock()
    shutdown_requested = {"done": False}

    def _request_shutdown(reason=None):
        with shutdown_lock:
            if shutdown_requested["done"]:
                return False
            shutdown_requested["done"] = True
        if reason:
            print(reason, flush=True)
        try:
            httpd.shutdown()
        except Exception:
            pass
        return True

    return _request_shutdown


def _owner_watchdog(
    httpd,
    owner_pid,
    *,
    poll_interval=2.0,
    exit_fn=os._exit,
    request_shutdown=None,
    cleanup_event=None,
    cleanup_timeout=10.0,
):
    """オーナー（OBS）の生存を監視し、消滅したらサーバーを終了させる。

    OBS の正常終了・クラッシュ・強制終了のいずれでも、終了イベント経由の
    停止処理に頼らずサーバーが残留しないようにするための仕組み。
    Windows では SYNCHRONIZE ハンドル保持＋WaitForSingleObject を優先し、
    取得不可時はポーリング（PID 再利用に備えたプロセス名照合付き）へフォールバックする。
    停止時は _stop_optional_modules() を直接呼ばず停止要求のみ発行し、
    メインスレッドの _cleanup_servers() 完了イベントを待ってから終了する
    （タイムアウト時のみ exit_fn で強制終了フォールバック）。
    """
    owner_gone = False
    if os.name == "nt":
        win_result = _wait_owner_exit_windows(
            owner_pid, poll_interval=poll_interval, cleanup_event=cleanup_event
        )
        if win_result is False:
            return
        if win_result is True:
            owner_gone = True

    if not owner_gone:
        owner_name = ""
        tick = 0
        while True:
            if cleanup_event is not None:
                if cleanup_event.wait(timeout=poll_interval):
                    return
            else:
                time.sleep(poll_interval)
            tick += 1
            if not _is_process_alive(owner_pid):
                break
            if tick % 5 == 1:
                name = _process_name(owner_pid)
                if name:
                    if not owner_name:
                        owner_name = name
                    elif name != owner_name:
                        break

    reason = f"Owner process {owner_pid} is gone. Stopping Unified Server..."
    if callable(request_shutdown):
        try:
            triggered = request_shutdown(reason)
        except TypeError:
            print(reason, flush=True)
            triggered = request_shutdown()
        except Exception:
            triggered = False
        if triggered is False and cleanup_event is not None and cleanup_event.is_set():
            return
    else:
        print(reason, flush=True)
        try:
            httpd.shutdown()
        except Exception:
            pass

    if cleanup_event is not None:
        if cleanup_event.wait(timeout=cleanup_timeout):
            return
    exit_fn(0)


def _warn_if_tls_store_unavailable(tls_info=None, stream=None):
    """起動時に TLS 証明書ストアの状態を確認し、0 件なら stderr へ目立つ警告を出す。"""
    info = SSL_CONTEXT_INFO if tls_info is None else tls_info
    out = sys.stderr if stream is None else stream
    if info and info.get("ok"):
        return False
    detail = (info or {}).get("error") or "CA certificates = 0"
    print(
        "\n"
        "========================================================================\n"
        "[TLS WARNING] 外部 HTTPS 用の CA 証明書ストアを確保できませんでした (ca_count=0)。\n"
        "  Twitch 連携 (OAuth / EventSub) や YouTube / 翻訳などの外部 HTTPS 通信は\n"
        "  CERTIFICATE_VERIFY_FAILED で失敗します (ローカル HTTP/OBS 連携は継続)。\n"
        f"  原因: {detail}\n"
        "  対処:\n"
        "    - macOS (python.org 版 Python): Install Certificates.command を実行\n"
        "    - または `pip3 install certifi` を実行\n"
        "    - または環境変数 SSL_CERT_FILE に CA バンドル (.pem) を指定\n"
        "========================================================================",
        file=out,
        flush=True,
    )
    return True


def _run_startup_updater_recovery(base_dir=None, data_dir=None):
    """起動時に未完の自己更新トランザクションを検知・復旧し、バージョン／実行形態定数を再同期する。"""
    target_base = BASE_DIR if base_dir is None else base_dir
    target_data = DATA_DIR if data_dir is None else data_dir
    from server import updater as _updater_mod
    from server import version as _version_mod
    from server import config as _config_mod
    from server import handler as _handler_mod

    rec = _updater_mod.recover_unfinished_transaction_on_startup(
        base_dir=target_base,
        data_dir=target_data,
    )
    if isinstance(rec, dict) and rec.get("action") in ("restored_from_backup", "finalized_completed"):
        refreshed_ver = _version_mod.resolve_app_version(target_base)
        refreshed_info = _config_mod.resolve_data_dir_info(base_dir=target_base)
        _version_mod.APP_VERSION = refreshed_ver
        _config_mod.APP_VERSION = refreshed_ver
        _handler_mod.APP_VERSION = refreshed_ver
        for attr, key in (
            ("INSTALL_MODE", "install_mode"),
            ("DATA_DIR_MODE", "data_dir_mode"),
            ("SELF_UPDATE_SUPPORTED", "self_update_supported"),
            ("SELF_UPDATE_DISABLED_REASON", "self_update_disabled_reason"),
        ):
            if key in refreshed_info:
                setattr(_config_mod, attr, refreshed_info[key])
                setattr(_handler_mod, attr, refreshed_info[key])
    return rec


def run():
    _redirect_stdio_if_needed()
    os.chdir(BASE_DIR)

    # Issue #231 Phase 2: 前回の更新処理が電源断等で中断されていた場合の起動時検知・復旧
    try:
        _run_startup_updater_recovery(base_dir=BASE_DIR, data_dir=DATA_DIR)
    except Exception as exc:
        print(
            f"[updater] 起動時の未完トランザクション確認でエラーが発生しました（起動は継続）: {type(exc).__name__}",
            file=sys.stderr,
            flush=True,
        )

    ensure_tls_certs_migrated()
    migrate_env_local_to_config()
    _apply_category_preset_overrides()

    _warn_if_tls_store_unavailable()

    # メインサーバー (port 8080)。互換用サブリスナー (旧 port 8000) は Issue #76 で廃止。
    # Issue #117 でループバック限定化し、LAN 向けは TLS (8443) のみになった
    try:
        http_servers = _start_http_loopback_servers()
    except PortInUseError as e:
        print(f"[server] 起動エラー: {e}", file=sys.stderr, flush=True)
        sys.exit(1)
    httpd = http_servers[0]

    # TLS (Issue #94 フェーズ1)。証明書が置かれている場合のみ HTTPS を併用する
    httpd_tls = _start_tls_server_if_configured()

    all_listeners = list(http_servers) + ([httpd_tls] if httpd_tls is not None else [])

    def _get_all_http_slot_metrics():
        active = 0
        limit = 0
        rejected = 0
        for listener in all_listeners:
            fn = getattr(listener, "get_http_slot_metrics", None)
            if callable(fn):
                m = fn()
                active += int(m.get("active", 0))
                limit += int(m.get("limit", 0))
                rejected += int(m.get("rejected", 0))
        return {"active": active, "limit": limit, "rejected": rejected}

    for listener in all_listeners:
        listener.get_all_http_slot_metrics = _get_all_http_slot_metrics

    # 認証付きシャットダウン API (POST /api/server/shutdown, Issue #156) および
    # _owner_watchdog で共有する冪等な停止コールバックを生成・登録する。
    _request_shutdown = _make_shutdown_requester(httpd)

    def _request_api_shutdown():
        return _request_shutdown(
            "Shutdown requested via authenticated API. Stopping Unified Server..."
        )

    for srv in all_listeners:
        srv.request_shutdown = _request_api_shutdown

    cleanup_lock = threading.Lock()
    cleanup_done = {"done": False}
    cleanup_complete = threading.Event()

    def _cleanup_servers():
        with cleanup_lock:
            if cleanup_done["done"]:
                return
            cleanup_done["done"] = True
        try:
            _stop_optional_modules()
            if httpd_tls is not None:
                try:
                    httpd_tls.shutdown()
                except Exception:
                    pass
                try:
                    httpd_tls.server_close()
                except Exception:
                    pass
            for srv in http_servers:
                if srv is not httpd:
                    try:
                        srv.shutdown()
                    except Exception:
                        pass
                try:
                    srv.server_close()
                except Exception:
                    pass
        finally:
            cleanup_complete.set()

    # 読み込み済みの任意常駐モジュールを起動する (Issue #37)
    start_optional_modules()

    # OBS (obs_mothership.lua / obs_widgets_launcher.lua) から起動された場合は、OBS の PID が
    # OBS_WIDGETS_OWNER_PID で渡される。オーナーの消滅を監視して自動終了する。
    # 手動起動 (start_server.command) では未設定のため監視しない。
    owner_pid = _parse_owner_pid(os.environ.get("OBS_WIDGETS_OWNER_PID", ""))
    if owner_pid is not None:
        watchdog = threading.Thread(
            target=_owner_watchdog,
            args=(httpd, owner_pid),
            kwargs={
                "request_shutdown": _request_shutdown,
                "cleanup_event": cleanup_complete,
            },
            daemon=True,
        )
        watchdog.start()
        print(f"Watching owner process PID {owner_pid} (server stops when it exits)", flush=True)

    def _handle_sigterm(_signum, _frame):
        raise SystemExit(0)

    if threading.current_thread() is threading.main_thread():
        try:
            signal.signal(signal.SIGTERM, _handle_sigterm)
        except Exception:
            pass

    try:
        httpd.serve_forever()
    except (KeyboardInterrupt, SystemExit):
        print("\nStopping Unified Server...", flush=True)
    finally:
        _cleanup_servers()


if __name__ == "__main__":
    run()

#!/usr/bin/env python3
"""Windows Embeddable Python 配布 ZIP の自動スモーク検証 (Issue #158)。

検証項目:
1. 日本語＋空白を含むパスへの ZipSlip 防御付き展開
2. 同梱 python/pythonw.exe による server.py の窓なし起動（host PYTHONPATH 隔離）
3. /Admin/・/Admin/js/admin.js・/api/config・/ リダイレクトの疎通確認
   および pythonw.exe 時の data/logs/server.log 生成確認
4. 未認証 POST /api/server/shutdown の 401 拒否と、
   GET /api/auth/token -> X-Widget-Token 付き POST /api/server/shutdown による正常停止
5. OBS_WIDGETS_OWNER_PID 指定起動後のオーナープロセス終了による watchdog 自動停止
6. 全プロセス非残留（PID 生存確認・ポート解放・展開ディレクトリの完全削除）

使い方:
    python3 tools/windows_smoke.py --zip dist/obs-widgets-v0.0.0-win64.zip
    python3 tools/windows_smoke.py --version 0.0.0
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import build_package  # noqa: E402

JAPANESE_SPACE_SUBPATH = Path("日本語 テスト フォルダ") / "配信 ウィジェット 検証"
ADMIN_EXPECTED_MARKERS = ("配信ウィジェット 管理画面", "widget-cards-grid")
_WIN_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_WIN_STILL_ACTIVE = 259
_WIN_ERROR_ACCESS_DENIED = 5


def _is_windows() -> bool:
    """実行環境が Windows かどうかを返す（テストで安全に差し替え可能にするため分離）。"""
    return os.name == "nt"


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def find_free_port() -> int:
    """利用可能なループバックポートを 1 つ確保して返す。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def is_port_free(port: int, host: str = "127.0.0.1") -> bool:
    """指定ポートにアクティブなリスナーが残っていないことを確認する。

    直前の HTTP 応答により TIME_WAIT が残る環境（Linux / Windows）でも誤検知しないよう、
    まず connect 失敗（リスナー不在）を確認し、POSIX では SO_REUSEADDR 付き bind でも検証する。
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.5)
        try:
            if probe.connect_ex((host, port)) == 0:
                return False
        except OSError:
            pass
    if not _is_windows():
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((host, port))
            except OSError:
                return False
    return True


def wait_for_port_free(port: int, timeout: float = 5.0) -> bool:
    """指定ポートが解放されるまで待機し、解放されたら True を返す。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if is_port_free(port):
            return True
        time.sleep(0.1)
    return is_port_free(port)


def is_process_alive(pid: int) -> bool:
    """OS に応じて PID が生存しているか確認する。"""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    if _is_windows():
        win_dll = getattr(ctypes, "WinDLL", None)
        if win_dll is None:
            return False
        k32 = win_dll("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.GetExitCodeProcess.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        k32.GetExitCodeProcess.restype = ctypes.c_int
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.CloseHandle.restype = ctypes.c_int

        handle = k32.OpenProcess(_WIN_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return ctypes.get_last_error() == _WIN_ERROR_ACCESS_DENIED
        try:
            exit_code = ctypes.c_uint32(0)
            ok = k32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
            if not ok:
                return ctypes.get_last_error() == _WIN_ERROR_ACCESS_DENIED
            return exit_code.value == _WIN_STILL_ACTIVE
        finally:
            try:
                k32.CloseHandle(handle)
            except Exception:
                pass
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def http_request(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = 5.0,
    follow_redirects: bool = True,
) -> tuple[int, dict[str, str], bytes]:
    """ローカル HTTP リクエストを実行し (status, lower_headers, body_bytes) を返す。"""
    req = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
    opener = (
        urllib.request.build_opener()
        if follow_redirects
        else urllib.request.build_opener(_NoRedirectHandler())
    )
    try:
        with opener.open(req, timeout=timeout) as resp:
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return int(resp.status), hdrs, resp.read()
    except urllib.error.HTTPError as exc:
        hdrs = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
        data = exc.read() if exc.fp is not None else b""
        return int(exc.code), hdrs, data


_STRIP_ENV_KEYS_UPPER = frozenset(
    {
        "PYTHONPATH",
        "PYTHONHOME",
        "PYTHONSTARTUP",
        "PYTHONUSERBASE",
        "OBS_WIDGETS_PORT",
        "OBS_WIDGETS_TLS_PORT",
        "OBS_WIDGETS_OWNER_PID",
        "OBS_WIDGETS_DATA_DIR",
        "OBS_WIDGETS_EXTENSIONS_DIR",
    }
)


def build_clean_server_env(
    port: int | None,
    *,
    owner_pid: int | None = None,
    data_dir: Path | str | None = None,
    base_env: dict[str, str] | None = None,
) -> dict[str, str]:
    """ホスト側 Python 環境変数を隔離しつつサーバー起動用環境変数辞書を構築する。"""
    source = os.environ if base_env is None else base_env
    env = {
        k: v
        for k, v in source.items()
        if str(k).upper() not in _STRIP_ENV_KEYS_UPPER
    }
    if port is not None:
        env["OBS_WIDGETS_PORT"] = str(port)
    if owner_pid is not None:
        env["OBS_WIDGETS_OWNER_PID"] = str(owner_pid)
    if data_dir is not None:
        env["OBS_WIDGETS_DATA_DIR"] = str(data_dir)
    return env


def spawn_server_process(
    python_exe: Path,
    server_py: Path,
    *,
    cwd: Path,
    env: dict[str, str],
    windowless: bool = True,
) -> subprocess.Popen:
    """server.py をサブプロセスで起動する。Windows の pythonw.exe では標準入出力を継承しない。"""
    kwargs: dict[str, object] = {
        "cwd": str(cwd),
        "env": env,
    }
    if _is_windows():
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if windowless:
            # Windows の subprocess.Popen は stdin/stdout/stderr のいずれか 1 つでも
            # 非 None だと STARTF_USESTDHANDLES を立てて残り 2 つに親プロセスの
            # 標準ハンドルを複製・継承してしまう。pythonw.exe 起動時に sys.stdout /
            # sys.stderr が None となり server.py の data/logs/server.log リダイレクトが
            # 発動する本番 (obs_widgets_launcher.lua の CreateProcessW bInheritHandles=0)
            # 相当挙動を再現するため、3 つとも未指定 (None) かつ close_fds=True で起動する。
            kwargs["close_fds"] = True
        else:
            kwargs["stdin"] = subprocess.DEVNULL
            kwargs["stdout"] = subprocess.DEVNULL
            kwargs["stderr"] = subprocess.DEVNULL
    else:
        kwargs["stdin"] = subprocess.DEVNULL
        kwargs["stdout"] = subprocess.DEVNULL
        kwargs["stderr"] = subprocess.DEVNULL
    return subprocess.Popen([str(python_exe), str(server_py)], **kwargs)


def wait_for_admin_ready(
    port: int,
    proc: subprocess.Popen,
    *,
    timeout: float = 20.0,
) -> tuple[int, dict[str, str], bytes]:
    """GET /Admin/ が HTTP 200 を返すまで待機する。プロセス異常終了時は即時失敗する。"""
    url = f"http://127.0.0.1:{port}/Admin/"
    deadline = time.monotonic() + timeout
    last_err: str | None = None
    while time.monotonic() < deadline:
        rc = proc.poll()
        if rc is not None:
            raise RuntimeError(f"server process exited prematurely with code {rc}")
        try:
            status, headers, body = http_request("GET", url, timeout=2.0)
            if status == 200:
                return status, headers, body
            last_err = f"HTTP {status}"
        except Exception as exc:
            last_err = str(exc)
        time.sleep(0.2)
    raise RuntimeError(f"server did not respond 200 at {url} within {timeout}s ({last_err})")


def verify_admin_and_endpoints(port: int, admin_body: bytes) -> None:
    """/Admin/ 本文・静的 JS・/api/config・ルートリダイレクトを検証する。"""
    html = admin_body.decode("utf-8", errors="replace")
    for marker in ADMIN_EXPECTED_MARKERS:
        if marker not in html:
            raise RuntimeError(f"/Admin/ response missing expected marker: {marker!r}")

    js_status, _, js_body = http_request("GET", f"http://127.0.0.1:{port}/Admin/js/admin.js")
    if js_status != 200 or not js_body:
        raise RuntimeError(f"/Admin/js/admin.js check failed: status={js_status}")

    cfg_status, _, cfg_body = http_request("GET", f"http://127.0.0.1:{port}/api/config")
    if cfg_status != 200:
        raise RuntimeError(f"/api/config check failed: status={cfg_status}")
    cfg_data = json.loads(cfg_body.decode("utf-8"))
    if not isinstance(cfg_data, dict):
        raise RuntimeError("/api/config did not return a JSON object")

    root_status, root_headers, _ = http_request(
        "GET", f"http://127.0.0.1:{port}/", follow_redirects=False
    )
    if root_status != 302 or "admin" not in root_headers.get("location", "").lower():
        raise RuntimeError(
            f"/ redirect check failed: status={root_status}, location={root_headers.get('location')!r}"
        )


def shutdown_server_via_api(port: int) -> None:
    """未認証拒否 (401) を確認した上で /api/auth/token -> /api/server/shutdown で停止要求を送る。"""
    unauth_status, _, _ = http_request(
        "POST",
        f"http://127.0.0.1:{port}/api/server/shutdown",
        headers={"Content-Type": "application/json"},
        body=b"{}",
    )
    if unauth_status != 401:
        raise RuntimeError(
            f"unauthenticated /api/server/shutdown expected 401, got {unauth_status}"
        )

    tok_status, _, tok_body = http_request("GET", f"http://127.0.0.1:{port}/api/auth/token")
    if tok_status != 200:
        raise RuntimeError(f"GET /api/auth/token failed: status={tok_status}")
    tok_json = json.loads(tok_body.decode("utf-8"))
    token = str(tok_json.get("api_token") or "").strip()
    if not token:
        raise RuntimeError("GET /api/auth/token returned empty api_token")

    shut_status, _, shut_body = http_request(
        "POST",
        f"http://127.0.0.1:{port}/api/server/shutdown",
        headers={
            "Content-Type": "application/json",
            "X-Widget-Token": token,
        },
        body=b"{}",
    )
    if shut_status != 200:
        raise RuntimeError(
            f"POST /api/server/shutdown failed: status={shut_status}, body={shut_body!r}"
        )


def _terminate_quietly(proc: subprocess.Popen | None) -> None:
    if proc is None:
        return
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=5.0)
    except Exception:
        try:
            proc.kill()
            proc.wait(timeout=3.0)
        except Exception:
            pass


def _remove_tree_with_retry(path: Path, timeout: float = 3.0) -> None:
    """展開先ディレクトリを完全削除し、ファイルロック（プロセス残留）が無いことを検証する。"""
    deadline = time.monotonic() + timeout
    last_exc: Exception | None = None
    while True:
        try:
            if path.exists():
                shutil.rmtree(path)
            return
        except OSError as exc:
            last_exc = exc
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    f"failed to remove extracted directory (possible lingering process lock): {path}: {last_exc}"
                ) from exc
            time.sleep(0.2)


def _dump_server_log_tail(data_dir: Path, max_lines: int = 80) -> None:
    log_path = data_dir / "logs" / "server.log"
    if not log_path.is_file():
        return
    try:
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return
    tail = "\n".join(lines[-max_lines:])
    print("--- server.log (tail) ---", file=sys.stderr)
    print(tail, file=sys.stderr)
    print("--- end server.log ---", file=sys.stderr)


def run_windows_smoke(
    zip_path: Path,
    *,
    pythonw_override: Path | None = None,
    python_override: Path | None = None,
    startup_timeout: float = 20.0,
    shutdown_timeout: float = 15.0,
    watchdog_timeout: float = 20.0,
) -> dict[str, object]:
    """配布 ZIP を日本語空白パスへ展開し、全スモーク項目を実行して結果サマリーを返す。"""
    zip_file = Path(zip_path).resolve()
    if not zip_file.is_file():
        raise RuntimeError(f"package ZIP not found: {zip_file}")

    use_bundled_python = pythonw_override is None and python_override is None
    if use_bundled_python and not _is_windows():
        raise RuntimeError(
            "bundled pythonw.exe execution requires Windows (use --pythonw-override/--python-override for non-Windows simulation)"
        )

    proc1: subprocess.Popen | None = None
    proc2: subprocess.Popen | None = None
    owner_proc: subprocess.Popen | None = None
    tracked_pids: list[int] = []
    pkg_root: Path | None = None
    smoke_data_dir: Path | None = None

    with tempfile.TemporaryDirectory(prefix="obs_win_smoke_") as tmp:
        extract_base = Path(tmp) / JAPANESE_SPACE_SUBPATH
        smoke_data_dir = Path(tmp) / "日本語 データ 保存先" / "data"
        try:
            # 1. 日本語空白パスへ ZipSlip 防御付き展開
            extracted_count = build_package.safe_extract_zip(zip_file, extract_base)
            top_entries = list(extract_base.iterdir())
            if len(top_entries) != 1 or not top_entries[0].is_dir():
                raise RuntimeError(
                    f"expected single top-level directory in ZIP, got: {[p.name for p in top_entries]}"
                )
            pkg_root = top_entries[0]

            server_py = pkg_root / "server.py"
            launcher_lua = pkg_root / "obs_widgets_launcher.lua"
            admin_html = pkg_root / "Admin" / "index.html"
            for req in (server_py, launcher_lua, admin_html):
                if not req.is_file():
                    raise RuntimeError(f"required package file missing: {req}")

            if use_bundled_python:
                pythonw_exe = pkg_root / "python" / "pythonw.exe"
                python_exe = pkg_root / "python" / "python.exe"
                for exe in (pythonw_exe, python_exe):
                    if not exe.is_file():
                        raise RuntimeError(f"bundled Python executable missing: {exe}")
            else:
                pythonw_exe = Path(pythonw_override or python_override).resolve()
                python_exe = Path(python_override or pythonw_override).resolve()
                for exe in (pythonw_exe, python_exe):
                    if not exe.is_file():
                        raise RuntimeError(f"override Python executable not found: {exe}")

            print(f"[smoke] extracted {extracted_count} files to: {pkg_root}")

            # 2. pythonw 起動 + /Admin/ 疎通 + 認証付きシャットダウン (OBS_WIDGETS_DATA_DIR 外部一時領域明示)
            port1 = find_free_port()
            env1 = build_clean_server_env(port1, data_dir=smoke_data_dir)
            proc1 = spawn_server_process(
                pythonw_exe,
                server_py,
                cwd=pkg_root,
                env=env1,
                windowless=use_bundled_python,
            )
            tracked_pids.append(proc1.pid)
            print(f"[smoke] started server (scenario 1: shutdown) pid={proc1.pid} port={port1}")

            _, _, admin_body = wait_for_admin_ready(port1, proc1, timeout=startup_timeout)
            verify_admin_and_endpoints(port1, admin_body)
            print("[smoke] /Admin/, /Admin/js/admin.js, /api/config, / redirect OK")

            server_log_path = smoke_data_dir / "logs" / "server.log"
            if use_bundled_python:
                if not server_log_path.is_file() or server_log_path.stat().st_size == 0:
                    raise RuntimeError(
                        f"pythonw.exe stdio redirect log missing or empty: {server_log_path}"
                    )
                print(f"[smoke] pythonw stdio redirect log verified: {server_log_path}")

            shutdown_server_via_api(port1)
            rc1 = proc1.wait(timeout=shutdown_timeout)
            if rc1 != 0:
                raise RuntimeError(f"server exited with non-zero code after shutdown API: {rc1}")
            if not wait_for_port_free(port1, timeout=5.0):
                raise RuntimeError(f"port {port1} was not released after shutdown")
            print(f"[smoke] authenticated shutdown OK (exit={rc1}, port {port1} released)")

            # 3. OBS_WIDGETS_OWNER_PID watchdog 自動停止
            owner_env = build_clean_server_env(None)
            owner_kwargs: dict[str, object] = {
                "cwd": str(pkg_root),
                "env": owner_env,
                "stdin": subprocess.DEVNULL,
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
            }
            if _is_windows():
                owner_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            owner_proc = subprocess.Popen(
                [str(python_exe), "-c", "import time; time.sleep(120)"],
                **owner_kwargs,
            )
            tracked_pids.append(owner_proc.pid)
            time.sleep(0.2)
            if owner_proc.poll() is not None:
                raise RuntimeError(
                    f"dummy owner process exited prematurely: code={owner_proc.returncode}"
                )

            port2 = find_free_port()
            env2 = build_clean_server_env(port2, owner_pid=owner_proc.pid, data_dir=smoke_data_dir)
            proc2 = spawn_server_process(
                pythonw_exe,
                server_py,
                cwd=pkg_root,
                env=env2,
                windowless=use_bundled_python,
            )
            tracked_pids.append(proc2.pid)
            print(
                f"[smoke] started server (scenario 2: watchdog) pid={proc2.pid} "
                f"owner_pid={owner_proc.pid} port={port2}"
            )

            wait_for_admin_ready(port2, proc2, timeout=startup_timeout)

            # オーナープロセスを終了し、watchdog がサーバーを自動停止することを検証
            _terminate_quietly(owner_proc)
            rc2 = proc2.wait(timeout=watchdog_timeout)
            if rc2 != 0:
                raise RuntimeError(f"server exited with non-zero code after owner exit: {rc2}")
            if not wait_for_port_free(port2, timeout=5.0):
                raise RuntimeError(f"port {port2} was not released after watchdog shutdown")
            print(f"[smoke] watchdog shutdown OK (exit={rc2}, port {port2} released)")

            # 4. 非残留検証 (全 PID 消滅 + ポート解放 + pkg_root 内 data/ 非生成 + 日本語空白ディレクトリの完全削除)
            if (pkg_root / "data").exists():
                raise RuntimeError(
                    f"unexpected data/ created inside package directory despite external OBS_WIDGETS_DATA_DIR: {pkg_root / 'data'}"
                )
            lingering = [pid for pid in tracked_pids if is_process_alive(pid)]
            if lingering:
                raise RuntimeError(f"lingering processes detected: {lingering}")
            _remove_tree_with_retry(extract_base, timeout=3.0)
            if extract_base.exists():
                raise RuntimeError(f"extracted directory still exists: {extract_base}")
            print("[smoke] non-retention verified (no lingering PIDs, ports free, tree removed)")

            return {
                "ok": True,
                "extracted_files": extracted_count,
                "pkg_root_name": pkg_root.name,
                "japanese_space_path": str(JAPANESE_SPACE_SUBPATH),
                "port_shutdown": port1,
                "port_watchdog": port2,
                "shutdown_exit_code": rc1,
                "watchdog_exit_code": rc2,
                "bundled_python": use_bundled_python,
            }
        except Exception:
            if smoke_data_dir is not None:
                _dump_server_log_tail(smoke_data_dir)
            raise
        finally:
            _terminate_quietly(proc1)
            _terminate_quietly(proc2)
            _terminate_quietly(owner_proc)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Windows Embeddable Python 配布 ZIP スモーク検証")
    parser.add_argument(
        "--zip",
        type=Path,
        default=None,
        help="検証対象の obs-widgets-vX.Y.Z-win64.zip パス（省略時は自動ビルド）",
    )
    parser.add_argument(
        "--version",
        default="0.0.0",
        help="--zip 省略時のビルドバージョン X.Y.Z (既定: 0.0.0)",
    )
    parser.add_argument(
        "--embed-python-zip",
        type=Path,
        default=None,
        help="--zip 省略時に build_package.py へ渡す事前取得済み Embeddable Python ZIP",
    )
    parser.add_argument(
        "--pythonw-override",
        type=Path,
        default=None,
        help="非 Windows シミュレーション用の pythonw 代替実行ファイル",
    )
    parser.add_argument(
        "--python-override",
        type=Path,
        default=None,
        help="非 Windows シミュレーション用の python 代替実行ファイル",
    )
    parser.add_argument("--startup-timeout", type=float, default=20.0)
    parser.add_argument("--shutdown-timeout", type=float, default=15.0)
    parser.add_argument("--watchdog-timeout", type=float, default=20.0)
    args = parser.parse_args(argv)

    try:
        if args.zip is not None:
            result = run_windows_smoke(
                args.zip,
                pythonw_override=args.pythonw_override,
                python_override=args.python_override,
                startup_timeout=args.startup_timeout,
                shutdown_timeout=args.shutdown_timeout,
                watchdog_timeout=args.watchdog_timeout,
            )
        else:
            with tempfile.TemporaryDirectory(prefix="obs_win_build_") as build_dir:
                build_argv = [
                    "obs-widgets",
                    args.version,
                    "--embed-python",
                    "--out",
                    build_dir,
                ]
                if args.embed_python_zip is not None:
                    build_argv.extend(["--embed-python-zip", str(args.embed_python_zip)])
                rc = build_package.main(build_argv)
                if rc != 0:
                    print(f"[smoke] build_package failed with code {rc}", file=sys.stderr)
                    return rc
                manifest = build_package.load_embed_python_manifest()
                built_zip = Path(build_dir) / f"obs-widgets-v{args.version}-{manifest['platform']}.zip"
                result = run_windows_smoke(
                    built_zip,
                    pythonw_override=args.pythonw_override,
                    python_override=args.python_override,
                    startup_timeout=args.startup_timeout,
                    shutdown_timeout=args.shutdown_timeout,
                    watchdog_timeout=args.watchdog_timeout,
                )
    except Exception as exc:
        print(f"[smoke] FAILED: {exc}", file=sys.stderr)
        return 1

    print(f"[smoke] PASS: {json.dumps(result, ensure_ascii=False)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

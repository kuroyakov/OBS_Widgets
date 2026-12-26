#!/usr/bin/env python3
"""
Issue #156: server.py の Windows 対応テスト
- sys.path 補完 (Embeddable Python ._pth 未編集相当)
- stdout/stderr None 時の data/logs リダイレクトおよび書込失敗フォールバック
- _owner_watchdog の Windows (ctypes) / POSIX 生存確認・PID 再利用検知・消滅時停止
- 認証付きシャットダウン経路 (POST /api/server/shutdown) の認証・Origin/LAN 拒否・正常停止
- ポート使用中判定 (WSAEADDRINUSE / WSAEACCES / SO_EXCLUSIVEADDRUSE / 二重起動防止)
"""

import ctypes
import errno
import http.client
import importlib.util
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

_SERVER_PY_PATH = os.path.join(REPO_ROOT, "server.py")
_SPEC = importlib.util.spec_from_file_location("obs_widgets_server_win_test", _SERVER_PY_PATH)
server_entry = importlib.util.module_from_spec(_SPEC)
assert _SPEC is not None and _SPEC.loader is not None
_SPEC.loader.exec_module(server_entry)

from server import config as server_config  # noqa: E402
from server import handler as server_handler  # noqa: E402


def _find_free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _make_win_oserror(winerror, err_no=None):
    exc = OSError(err_no if err_no is not None else winerror, f"WinError {winerror}")
    exc.winerror = winerror
    return exc


class TestSysPathBootstrap(unittest.TestCase):
    def test_inserts_base_dir_when_missing(self):
        fake_path = ["/python314.zip", "/python"]
        added = server_entry._ensure_base_dir_in_sys_path(
            base_dir=REPO_ROOT, sys_path=fake_path
        )
        self.assertTrue(added)
        self.assertEqual(fake_path[0], os.path.abspath(REPO_ROOT))

    def test_does_not_duplicate_when_already_present(self):
        fake_path = [os.path.abspath(REPO_ROOT), "/python314.zip"]
        added = server_entry._ensure_base_dir_in_sys_path(
            base_dir=REPO_ROOT, sys_path=fake_path
        )
        self.assertFalse(added)
        self.assertEqual(len(fake_path), 2)

    def test_empty_entry_does_not_suppress_base_dir_insertion(self):
        fake_path = ["", "/python314.zip"]
        added = server_entry._ensure_base_dir_in_sys_path(
            base_dir=REPO_ROOT, sys_path=fake_path
        )
        self.assertTrue(added)
        self.assertEqual(fake_path[0], os.path.abspath(REPO_ROOT))

    def test_embeddable_like_subprocess_without_repo_in_sys_path(self):
        script = (
            "import importlib.util, os, sys\n"
            "repo = os.path.abspath(sys.argv[1])\n"
            "sys.path[:] = [p for p in sys.path if p and os.path.abspath(p) != repo]\n"
            "spec = importlib.util.spec_from_file_location('srv_boot', os.path.join(repo, 'server.py'))\n"
            "mod = importlib.util.module_from_spec(spec)\n"
            "spec.loader.exec_module(mod)\n"
            "assert os.path.abspath(repo) in [os.path.abspath(p) for p in sys.path if p]\n"
            "assert hasattr(mod, 'UnifiedWidgetHandler')\n"
            "print('BOOT_OK')\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", script, REPO_ROOT],
            cwd=tempfile.gettempdir(),
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn("BOOT_OK", proc.stdout)


class TestStdioRedirect(unittest.TestCase):
    def test_noop_when_stdout_and_stderr_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = os.path.join(tmp, "logs")
            result = server_entry._redirect_stdio_if_needed(log_dir=log_dir)
            self.assertIsNone(result)
            self.assertFalse(os.path.exists(log_dir))

    def test_redirects_both_when_none_and_supports_handler_log_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = os.path.join(tmp, "data", "logs")
            orig_out, orig_err = sys.stdout, sys.stderr
            redirected = None
            try:
                sys.stdout = None
                sys.stderr = None
                redirected = server_entry._redirect_stdio_if_needed(log_dir=log_dir)
                self.assertIsNotNone(redirected)
                self.assertIsNotNone(sys.stdout)
                self.assertIsNotNone(sys.stderr)
                print("hello-from-stdout", flush=True)
                print("hello-from-stderr", file=sys.stderr, flush=True)

                h = server_handler.UnifiedWidgetHandler.__new__(
                    server_handler.UnifiedWidgetHandler
                )
                h.client_address = ("127.0.0.1", 55555)
                h.log_message('"%s" %s %s', "GET /api/status HTTP/1.1", "200", "-")
            finally:
                sys.stdout = orig_out
                sys.stderr = orig_err
                if redirected is not None:
                    redirected.close()

            log_file = os.path.join(log_dir, "server.log")
            self.assertTrue(os.path.isfile(log_file))
            with open(log_file, "r", encoding="utf-8") as f:
                content = f.read()
            self.assertIn("hello-from-stdout", content)
            self.assertIn("hello-from-stderr", content)
            self.assertIn("GET /api/status HTTP/1.1", content)

    def test_redirects_only_missing_stream(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = os.path.join(tmp, "logs")
            orig_out, orig_err = sys.stdout, sys.stderr
            custom_out = io.StringIO()
            redirected = None
            try:
                sys.stdout = custom_out
                sys.stderr = None
                redirected = server_entry._redirect_stdio_if_needed(log_dir=log_dir)
                self.assertIs(sys.stdout, custom_out)
                self.assertIsNotNone(sys.stderr)
                print("only-stdout")
                print("only-stderr", file=sys.stderr, flush=True)
            finally:
                sys.stdout = orig_out
                sys.stderr = orig_err
                if redirected is not None:
                    redirected.close()

            self.assertIn("only-stdout", custom_out.getvalue())
            with open(os.path.join(log_dir, "server.log"), "r", encoding="utf-8") as f:
                self.assertIn("only-stderr", f.read())

    def test_fallback_to_devnull_when_log_open_fails(self):
        orig_out, orig_err = sys.stdout, sys.stderr
        redirected = None
        try:
            sys.stdout = None
            sys.stderr = None
            with mock.patch.object(
                os, "makedirs", side_effect=PermissionError("read-only fs")
            ):
                redirected = server_entry._redirect_stdio_if_needed(
                    log_dir="/nonexistent/forbidden/logs"
                )
            self.assertIsNotNone(redirected)
            self.assertIsNotNone(sys.stdout)
            self.assertIsNotNone(sys.stderr)
            print("must-not-crash", flush=True)
            print("stderr-must-not-crash", file=sys.stderr, flush=True)
        finally:
            sys.stdout = orig_out
            sys.stderr = orig_err
            if redirected is not None:
                redirected.close()

    def test_fallback_to_null_stream_when_both_log_and_devnull_fail(self):
        orig_out, orig_err = sys.stdout, sys.stderr
        redirected = None
        try:
            sys.stdout = None
            sys.stderr = None
            with (
                mock.patch.object(os, "makedirs", side_effect=OSError("no perms")),
                mock.patch("builtins.open", side_effect=OSError("cannot open")),
            ):
                redirected = server_entry._redirect_stdio_if_needed(
                    log_dir="/nonexistent/logs"
                )
            self.assertIsInstance(redirected, server_entry._NullTextStream)
            print("null-stream-ok", flush=True)
            print("null-stderr-ok", file=sys.stderr, flush=True)
        finally:
            sys.stdout = orig_out
            sys.stderr = orig_err

    def test_safe_text_stream_swallows_runtime_write_and_flush_oserror(self):
        broken = mock.MagicMock()
        broken.write.side_effect = OSError("disk full")
        broken.flush.side_effect = OSError("disk full")
        broken.writelines.side_effect = OSError("disk full")
        stream = server_entry._SafeTextStream(broken, path="/tmp/server.log")
        self.assertEqual(stream.write("abc"), 0)
        self.assertIsNone(stream.writelines(["a\n", "b\n"]))
        self.assertIsNone(stream.flush())

    def test_resolve_server_log_dir_respects_env_and_boundaries(self):
        with tempfile.TemporaryDirectory() as tmp:
            custom_abs = os.path.join(tmp, "custom_data")
            self.assertEqual(
                server_entry._resolve_server_log_dir(
                    base_dir=tmp, environ={"OBS_WIDGETS_DATA_DIR": custom_abs}
                ),
                os.path.join(custom_abs, "logs"),
            )
            self.assertEqual(
                server_entry._resolve_server_log_dir(
                    base_dir=tmp, environ={"OBS_WIDGETS_DATA_DIR": "rel_data"}
                ),
                os.path.join(tmp, "rel_data", "logs"),
            )
            self.assertEqual(
                server_entry._resolve_server_log_dir(
                    base_dir=tmp, environ={"OBS_WIDGETS_DATA_DIR": "   "}
                ),
                os.path.join(tmp, "data", "logs"),
            )

    def test_resolve_server_log_dir_matches_config_resolve_data_dir_across_all_modes(self):
        win_users = "C:\\" + "Users"
        mac_users = "/" + "Users"
        lin_home = "/" + "home"
        with tempfile.TemporaryDirectory() as pkg_dir:
            marker = os.path.join(pkg_dir, ".obs-widgets-package.json")
            with open(marker, "w", encoding="utf-8") as fh:
                json.dump({"package": "obs-widgets", "version": "1.4.0"}, fh)

            cases = [
                ("win32", {"APPDATA": win_users + r"\テスト ユーザー\AppData\Roaming"}),
                ("win32", {"USERPROFILE": win_users + r"\SampleWin"}),
                ("win32", {"APPDATA": win_users + r"\SampleWin\AppData\Roaming", "OBS_WIDGETS_DATA_DIR": r"E:\LogsData"}),
                ("darwin", {"HOME": mac_users + "/samplemac"}),
                ("linux", {"XDG_DATA_HOME": "/opt/xdg", "HOME": lin_home + "/samplelin"}),
                ("linux", {"XDG_DATA_HOME": "rel/xdg", "HOME": lin_home + "/samplelin"}),
            ]
            for plat, env in cases:
                with self.subTest(mode="package", plat=plat, env=env):
                    path_mod = server_entry.ntpath if plat == "win32" else server_entry.posixpath
                    expected = path_mod.join(
                        server_config.resolve_data_dir(base_dir=pkg_dir, environ=env, platform=plat),
                        "logs",
                    )
                    actual = server_entry._resolve_server_log_dir(
                        base_dir=pkg_dir, environ=env, platform=plat
                    )
                    self.assertEqual(actual, expected)

            # .git 混在時は開発環境 <pkg_dir>/data/logs で一致すること
            with open(os.path.join(pkg_dir, ".git"), "w", encoding="utf-8") as fh:
                fh.write("gitdir: ../.git/modules/upstream\n")
            for plat, env in cases:
                with self.subTest(mode="dev_git", plat=plat, env=env):
                    path_mod = server_entry.ntpath if plat == "win32" else server_entry.posixpath
                    expected = path_mod.join(
                        server_config.resolve_data_dir(base_dir=pkg_dir, environ=env, platform=plat),
                        "logs",
                    )
                    actual = server_entry._resolve_server_log_dir(
                        base_dir=pkg_dir, environ=env, platform=plat
                    )
                    self.assertEqual(actual, expected)

    def test_default_log_rotation_limit_is_5mb(self):
        self.assertEqual(server_entry._SERVER_LOG_MAX_BYTES, 5 * 1024 * 1024)

    def test_rotates_log_on_startup_at_limit_and_keeps_one_generation(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = os.path.join(tmp, "logs")
            os.makedirs(log_dir, exist_ok=True)
            log_path = os.path.join(log_dir, "server.log")
            backup_path = f"{log_path}.1"
            first_gen = "A" * 1024
            with open(log_path, "w", encoding="utf-8") as f:
                f.write(first_gen)

            orig_out, orig_err = sys.stdout, sys.stderr
            redirected = None
            try:
                sys.stdout = None
                sys.stderr = None
                redirected = server_entry._redirect_stdio_if_needed(
                    log_dir=log_dir, max_bytes=1024
                )
                print("second-gen-start", flush=True)
            finally:
                sys.stdout = orig_out
                sys.stderr = orig_err
                if redirected is not None:
                    redirected.close()

            self.assertTrue(os.path.isfile(backup_path))
            with open(backup_path, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), first_gen)
            with open(log_path, "r", encoding="utf-8") as f:
                content = f.read()
            self.assertIn("second-gen-start", content)
            self.assertNotIn(first_gen, content)

            # 2 回目のローテーションで .1 が上書きされ、.2 は増えない（1 世代維持）
            second_gen = "B" * 1200
            with open(log_path, "w", encoding="utf-8") as f:
                f.write(second_gen)
            redirected = None
            try:
                sys.stdout = None
                sys.stderr = None
                redirected = server_entry._redirect_stdio_if_needed(
                    log_dir=log_dir, max_bytes=1024
                )
                print("third-gen-start", flush=True)
            finally:
                sys.stdout = orig_out
                sys.stderr = orig_err
                if redirected is not None:
                    redirected.close()

            with open(backup_path, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), second_gen)
            self.assertFalse(os.path.exists(f"{log_path}.2"))
            with open(log_path, "r", encoding="utf-8") as f:
                self.assertIn("third-gen-start", f.read())

    def test_does_not_rotate_log_below_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = os.path.join(tmp, "logs")
            os.makedirs(log_dir, exist_ok=True)
            log_path = os.path.join(log_dir, "server.log")
            existing = "X" * 1023
            with open(log_path, "w", encoding="utf-8") as f:
                f.write(existing)

            orig_out, orig_err = sys.stdout, sys.stderr
            redirected = None
            try:
                sys.stdout = None
                sys.stderr = None
                redirected = server_entry._redirect_stdio_if_needed(
                    log_dir=log_dir, max_bytes=1024
                )
                print("appended-line", flush=True)
            finally:
                sys.stdout = orig_out
                sys.stderr = orig_err
                if redirected is not None:
                    redirected.close()

            self.assertFalse(os.path.exists(f"{log_path}.1"))
            with open(log_path, "r", encoding="utf-8") as f:
                content = f.read()
            self.assertTrue(content.startswith(existing))
            self.assertIn("appended-line", content)

    def test_continues_appending_when_log_rotation_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = os.path.join(tmp, "logs")
            os.makedirs(log_dir, exist_ok=True)
            log_path = os.path.join(log_dir, "server.log")
            existing = "Y" * 2048
            with open(log_path, "w", encoding="utf-8") as f:
                f.write(existing)

            orig_out, orig_err = sys.stdout, sys.stderr
            redirected = None
            try:
                sys.stdout = None
                sys.stderr = None
                with mock.patch.object(
                    os, "replace", side_effect=PermissionError("locked by another process")
                ):
                    redirected = server_entry._redirect_stdio_if_needed(
                        log_dir=log_dir, max_bytes=1024
                    )
                print("continued-after-rotate-error", flush=True)
            finally:
                sys.stdout = orig_out
                sys.stderr = orig_err
                if redirected is not None:
                    redirected.close()

            self.assertFalse(os.path.exists(f"{log_path}.1"))
            with open(log_path, "r", encoding="utf-8") as f:
                content = f.read()
            self.assertTrue(content.startswith(existing))
            self.assertIn("continued-after-rotate-error", content)


class TestOwnerWatchdogAndProcessCheck(unittest.TestCase):
    def test_parse_owner_pid_boundaries(self):
        self.assertEqual(server_entry._parse_owner_pid("12345"), 12345)
        self.assertEqual(server_entry._parse_owner_pid("  42 \n"), 42)
        for bad in ("", "   ", "0", "-1", "abc", "12.3", "²", None):
            with self.subTest(raw=bad):
                self.assertIsNone(server_entry._parse_owner_pid(bad))

    def test_is_process_alive_windows_still_active(self):
        k32 = mock.MagicMock()
        k32.OpenProcess.return_value = 0x1234

        def fake_get_exit_code(_handle, ptr):
            ctypes.cast(ptr, ctypes.POINTER(ctypes.c_uint32)).contents.value = 259
            return 1

        k32.GetExitCodeProcess.side_effect = fake_get_exit_code
        self.assertTrue(
            server_entry._is_process_alive_windows(
                4321, kernel32=k32, get_last_error=lambda: 0
            )
        )
        k32.OpenProcess.assert_called_once_with(
            server_entry._WIN_PROCESS_QUERY_LIMITED_INFORMATION, False, 4321
        )
        k32.CloseHandle.assert_called_once_with(0x1234)

    def test_is_process_alive_windows_exited_process(self):
        k32 = mock.MagicMock()
        k32.OpenProcess.return_value = 0x5678

        def fake_get_exit_code(_handle, ptr):
            ctypes.cast(ptr, ctypes.POINTER(ctypes.c_uint32)).contents.value = 0
            return 1

        k32.GetExitCodeProcess.side_effect = fake_get_exit_code
        self.assertFalse(
            server_entry._is_process_alive_windows(
                4321, kernel32=k32, get_last_error=lambda: 0
            )
        )
        k32.CloseHandle.assert_called_once_with(0x5678)

    def test_is_process_alive_windows_open_failed_error_classification(self):
        k32 = mock.MagicMock()
        k32.OpenProcess.return_value = 0
        # ERROR_ACCESS_DENIED (5): process exists but elevated/protected
        self.assertTrue(
            server_entry._is_process_alive_windows(
                4321, kernel32=k32, get_last_error=lambda: 5
            )
        )
        # ERROR_INVALID_PARAMETER (87): PID does not exist
        self.assertFalse(
            server_entry._is_process_alive_windows(
                4321, kernel32=k32, get_last_error=lambda: 87
            )
        )
        k32.CloseHandle.assert_not_called()

    def test_is_process_alive_windows_get_exit_code_failure_closes_handle(self):
        k32 = mock.MagicMock()
        k32.OpenProcess.return_value = 0x9999
        k32.GetExitCodeProcess.return_value = 0
        self.assertFalse(
            server_entry._is_process_alive_windows(
                4321, kernel32=k32, get_last_error=lambda: 6
            )
        )
        k32.CloseHandle.assert_called_once_with(0x9999)

    def test_is_process_alive_windows_invalid_pids(self):
        k32 = mock.MagicMock()
        for bad in (0, -10, False, True, "123", None):
            with self.subTest(pid=bad):
                self.assertFalse(
                    server_entry._is_process_alive_windows(bad, kernel32=k32)
                )
        k32.OpenProcess.assert_not_called()

    def test_process_name_windows_reads_image_path_and_closes_handle(self):
        k32 = mock.MagicMock()
        k32.OpenProcess.return_value = 0x2222

        def fake_query(_handle, _flags, buf, _size_ptr):
            buf.value = r"C:\Program Files\obs-studio\bin\64bit\obs64.exe"
            return 1

        k32.QueryFullProcessImageNameW.side_effect = fake_query
        name = server_entry._process_name_windows(1000, kernel32=k32)
        self.assertEqual(name, r"C:\Program Files\obs-studio\bin\64bit\obs64.exe")
        k32.CloseHandle.assert_called_once_with(0x2222)

    def test_is_process_alive_dispatches_without_os_kill_on_windows(self):
        with (
            mock.patch.object(server_entry.os, "name", "nt"),
            mock.patch.object(
                server_entry, "_is_process_alive_windows", return_value=True
            ) as win_mock,
            mock.patch.object(server_entry.os, "kill") as kill_mock,
        ):
            self.assertTrue(server_entry._is_process_alive(9999))
            win_mock.assert_called_once_with(9999)
            kill_mock.assert_not_called()

    def test_is_process_alive_posix_handles_eperm_and_esrch(self):
        with mock.patch.object(server_entry.os, "kill", return_value=None):
            self.assertTrue(server_entry._is_process_alive_posix(1234))
        with mock.patch.object(server_entry.os, "kill", side_effect=PermissionError("EPERM")):
            self.assertTrue(server_entry._is_process_alive_posix(1234))
        with mock.patch.object(server_entry.os, "kill", side_effect=ProcessLookupError("ESRCH")):
            self.assertFalse(server_entry._is_process_alive_posix(1234))
        self.assertFalse(server_entry._is_process_alive_posix(0))
        self.assertFalse(server_entry._is_process_alive_posix(True))

    def test_owner_watchdog_stops_server_when_owner_disappears(self):
        httpd = mock.MagicMock()
        exit_codes = []
        alive_seq = iter([True, True, False])
        with (
            mock.patch.object(
                server_entry, "_is_process_alive", side_effect=lambda _pid: next(alive_seq)
            ),
            mock.patch.object(server_entry, "_process_name", return_value="obs64.exe"),
            mock.patch.object(server_entry, "_stop_optional_modules") as stop_opt,
        ):
            server_entry._owner_watchdog(
                httpd,
                9999,
                poll_interval=0.0,
                exit_fn=lambda code: exit_codes.append(code),
            )
        stop_opt.assert_not_called()
        httpd.shutdown.assert_called_once()
        self.assertEqual(exit_codes, [0])

    def test_owner_watchdog_stops_server_on_pid_reuse_name_change(self):
        httpd = mock.MagicMock()
        exit_codes = []
        names = iter(["obs64.exe", "notepad.exe"])
        with (
            mock.patch.object(server_entry, "_is_process_alive", return_value=True),
            mock.patch.object(
                server_entry, "_process_name", side_effect=lambda _pid: next(names)
            ),
            mock.patch.object(server_entry, "_stop_optional_modules") as stop_opt,
        ):
            server_entry._owner_watchdog(
                httpd,
                9999,
                poll_interval=0.0,
                exit_fn=lambda code: exit_codes.append(code),
            )
        stop_opt.assert_not_called()
        httpd.shutdown.assert_called_once()
        self.assertEqual(exit_codes, [0])

    def test_owner_watchdog_waits_for_cleanup_event_without_calling_exit_fn(self):
        httpd = mock.MagicMock()
        cleanup_event = threading.Event()
        exit_codes = []
        requester = server_entry._make_shutdown_requester(httpd)

        def fake_shutdown():
            # メインスレッドの _cleanup_servers() 完了を模擬する
            cleanup_event.set()

        httpd.shutdown.side_effect = fake_shutdown
        with (
            mock.patch.object(server_entry, "_is_process_alive", return_value=False),
            mock.patch.object(server_entry, "_stop_optional_modules") as stop_opt,
        ):
            server_entry._owner_watchdog(
                httpd,
                9999,
                poll_interval=0.0,
                exit_fn=lambda code: exit_codes.append(code),
                request_shutdown=requester,
                cleanup_event=cleanup_event,
                cleanup_timeout=1.0,
            )
        stop_opt.assert_not_called()
        httpd.shutdown.assert_called_once()
        self.assertEqual(exit_codes, [])

    def test_owner_watchdog_falls_back_to_exit_fn_on_cleanup_timeout(self):
        httpd = mock.MagicMock()
        cleanup_event = threading.Event()
        exit_codes = []
        requester = server_entry._make_shutdown_requester(httpd)
        with (
            mock.patch.object(server_entry, "_is_process_alive", return_value=False),
            mock.patch.object(server_entry, "_stop_optional_modules") as stop_opt,
        ):
            server_entry._owner_watchdog(
                httpd,
                9999,
                poll_interval=0.0,
                exit_fn=lambda code: exit_codes.append(code),
                request_shutdown=requester,
                cleanup_event=cleanup_event,
                cleanup_timeout=0.02,
            )
        stop_opt.assert_not_called()
        httpd.shutdown.assert_called_once()
        self.assertEqual(exit_codes, [0])

    def test_owner_watchdog_exits_quietly_when_cleanup_event_already_set(self):
        httpd = mock.MagicMock()
        cleanup_event = threading.Event()
        cleanup_event.set()
        exit_codes = []
        with mock.patch.object(server_entry, "_is_process_alive") as alive_mock:
            server_entry._owner_watchdog(
                httpd,
                9999,
                poll_interval=5.0,
                exit_fn=lambda code: exit_codes.append(code),
                cleanup_event=cleanup_event,
                cleanup_timeout=1.0,
            )
        alive_mock.assert_not_called()
        httpd.shutdown.assert_not_called()
        self.assertEqual(exit_codes, [])

    def test_wait_owner_exit_windows_detects_exit_and_closes_handle(self):
        k32 = mock.MagicMock()
        k32.OpenProcess.return_value = 0x4444
        k32.WaitForSingleObject.side_effect = [
            server_entry._WIN_WAIT_TIMEOUT,
            server_entry._WIN_WAIT_OBJECT_0,
        ]
        result = server_entry._wait_owner_exit_windows(
            4321, poll_interval=0.05, cleanup_event=threading.Event(), kernel32=k32
        )
        self.assertTrue(result)
        k32.OpenProcess.assert_called_once_with(
            server_entry._WIN_SYNCHRONIZE, False, 4321
        )
        self.assertEqual(k32.WaitForSingleObject.call_count, 2)
        k32.CloseHandle.assert_called_once_with(0x4444)

    def test_wait_owner_exit_windows_stops_on_cleanup_event_and_closes_handle(self):
        k32 = mock.MagicMock()
        k32.OpenProcess.return_value = 0x5555
        cleanup_event = threading.Event()

        def fake_wait(_handle, _timeout):
            cleanup_event.set()
            return server_entry._WIN_WAIT_TIMEOUT

        k32.WaitForSingleObject.side_effect = fake_wait
        result = server_entry._wait_owner_exit_windows(
            4321, poll_interval=0.05, cleanup_event=cleanup_event, kernel32=k32
        )
        self.assertFalse(result)
        k32.CloseHandle.assert_called_once_with(0x5555)

    def test_owner_watchdog_windows_uses_handle_wait_and_falls_back_on_open_failure(self):
        httpd = mock.MagicMock()
        cleanup_event = threading.Event()
        httpd.shutdown.side_effect = cleanup_event.set
        exit_codes = []
        with (
            mock.patch.object(server_entry.os, "name", "nt"),
            mock.patch.object(
                server_entry, "_wait_owner_exit_windows", return_value=True
            ) as wait_win,
            mock.patch.object(server_entry, "_is_process_alive") as alive_mock,
        ):
            server_entry._owner_watchdog(
                httpd,
                4321,
                poll_interval=0.0,
                exit_fn=lambda code: exit_codes.append(code),
                request_shutdown=server_entry._make_shutdown_requester(httpd),
                cleanup_event=cleanup_event,
                cleanup_timeout=1.0,
            )
        wait_win.assert_called_once()
        alive_mock.assert_not_called()
        httpd.shutdown.assert_called_once()
        self.assertEqual(exit_codes, [])

        # OpenProcess 失敗等で None が返った場合はポーリングへフォールバックする
        httpd2 = mock.MagicMock()
        cleanup_event2 = threading.Event()
        httpd2.shutdown.side_effect = cleanup_event2.set
        exit_codes2 = []
        with (
            mock.patch.object(server_entry.os, "name", "nt"),
            mock.patch.object(
                server_entry, "_wait_owner_exit_windows", return_value=None
            ),
            mock.patch.object(server_entry, "_is_process_alive", return_value=False) as alive2,
        ):
            server_entry._owner_watchdog(
                httpd2,
                4321,
                poll_interval=0.0,
                exit_fn=lambda code: exit_codes2.append(code),
                request_shutdown=server_entry._make_shutdown_requester(httpd2),
                cleanup_event=cleanup_event2,
                cleanup_timeout=1.0,
            )
        alive2.assert_called_once_with(4321)
        httpd2.shutdown.assert_called_once()
        self.assertEqual(exit_codes2, [])

    def test_make_shutdown_requester_is_idempotent_sequential_and_concurrent(self):
        httpd_seq = mock.MagicMock()
        requester_seq = server_entry._make_shutdown_requester(httpd_seq)
        self.assertTrue(requester_seq("first"))
        self.assertFalse(requester_seq("second"))
        self.assertFalse(requester_seq("third"))
        httpd_seq.shutdown.assert_called_once()

        httpd_conc = mock.MagicMock()
        requester_conc = server_entry._make_shutdown_requester(httpd_conc)
        worker_count = 8
        barrier = threading.Barrier(worker_count)
        results = []
        results_lock = threading.Lock()

        def worker():
            barrier.wait(timeout=3.0)
            res = requester_conc()
            with results_lock:
                results.append(res)

        threads = [threading.Thread(target=worker) for _ in range(worker_count)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=3.0)

        self.assertEqual(results.count(True), 1)
        self.assertEqual(results.count(False), worker_count - 1)
        httpd_conc.shutdown.assert_called_once()


class TestPortInUseAndDoubleLaunch(unittest.TestCase):
    def test_is_addr_in_use_error_posix_and_windows(self):
        with mock.patch.object(server_entry.os, "name", "posix"):
            self.assertTrue(
                server_entry._is_addr_in_use_error(OSError(errno.EADDRINUSE, "in use"))
            )
            self.assertFalse(
                server_entry._is_addr_in_use_error(OSError(errno.EAFNOSUPPORT, "no v6"))
            )

        with mock.patch.object(server_entry.os, "name", "nt"):
            self.assertTrue(
                server_entry._is_addr_in_use_error(_make_win_oserror(10048))
            )
            self.assertTrue(
                server_entry._is_addr_in_use_error(_make_win_oserror(10013))
            )
            self.assertFalse(
                server_entry._is_addr_in_use_error(_make_win_oserror(10049))
            )

    def test_windows_server_bind_disables_reuseaddr_and_sets_exclusive_opt(self):
        srv = server_entry.ResilientThreadingHTTPServer.__new__(
            server_entry.ResilientThreadingHTTPServer
        )
        srv.allow_reuse_address = True
        srv.socket = mock.MagicMock()
        with (
            mock.patch.object(server_entry.os, "name", "nt"),
            mock.patch.object(server_entry.socket, "SO_EXCLUSIVEADDRUSE", -5, create=True),
            mock.patch.object(
                server_entry.ThreadingHTTPServer, "server_bind"
            ) as super_bind,
        ):
            srv.server_bind()
        self.assertFalse(srv.allow_reuse_address)
        srv.socket.setsockopt.assert_called_once_with(
            server_entry.socket.SOL_SOCKET, -5, 1
        )
        super_bind.assert_called_once()

    def test_create_server_on_port_does_not_fallback_on_win_addr_in_use(self):
        win_err = _make_win_oserror(10048)
        with (
            mock.patch.object(server_entry.os, "name", "nt"),
            mock.patch.object(
                server_entry, "DualStackThreadingHTTPServer", side_effect=win_err
            ) as v6_cls,
            mock.patch.object(
                server_entry, "ResilientThreadingHTTPServer"
            ) as v4_cls,
        ):
            with self.assertRaises(OSError) as ctx:
                server_entry._create_server_on_port(8080, retries=2, retry_interval=0.0)
        self.assertIs(ctx.exception, win_err)
        self.assertEqual(v6_cls.call_count, 2)
        v4_cls.assert_not_called()

    def test_start_http_loopback_servers_raises_port_in_use_and_closes_partial_listener(self):
        first_srv = mock.MagicMock()
        first_srv.server_address = ("127.0.0.1", 8080)
        in_use = OSError(errno.EADDRINUSE, "Address already in use")

        def fake_create(host, _port):
            if host == "127.0.0.1":
                return first_srv
            raise in_use

        with mock.patch.object(
            server_entry, "_create_loopback_server", side_effect=fake_create
        ):
            with self.assertRaises(server_entry.PortInUseError) as ctx:
                server_entry._start_http_loopback_servers()
        self.assertEqual(ctx.exception.host, "::1")
        first_srv.server_close.assert_called_once()

    def test_start_http_loopback_servers_continues_when_ipv6_unsupported(self):
        first_srv = mock.MagicMock()
        first_srv.server_address = ("127.0.0.1", 8080)

        def fake_create(host, _port):
            if host == "127.0.0.1":
                return first_srv
            raise OSError(errno.EAFNOSUPPORT, "IPv6 disabled")

        with mock.patch.object(
            server_entry, "_create_loopback_server", side_effect=fake_create
        ):
            servers = server_entry._start_http_loopback_servers()
        self.assertEqual(servers, [first_srv])

    def test_double_launch_exits_clearly_when_port_is_occupied(self):
        port = _find_free_port()
        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        blocker.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        blocker.bind(("127.0.0.1", port))
        blocker.listen(1)
        try:
            with tempfile.TemporaryDirectory() as tmp_data:
                env = os.environ.copy()
                env["OBS_WIDGETS_PORT"] = str(port)
                env["OBS_WIDGETS_DATA_DIR"] = tmp_data
                env.pop("OBS_WIDGETS_TLS_PORT", None)
                proc = subprocess.run(
                    [sys.executable, "server.py"],
                    cwd=REPO_ROOT,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn(str(port), proc.stderr)
            self.assertNotIn("Traceback", proc.stderr)
        finally:
            blocker.close()


class _SpoofedClientHTTPServer(ThreadingHTTPServer):
    """実ハンドラ経路の _client_is_local() を検証するために client_address を差し替えるテスト用サーバー。"""

    override_client_address = None

    def finish_request(self, request, client_address):
        addr = self.override_client_address or client_address
        super().finish_request(request, addr)


class TestAuthenticatedShutdownEndpoint(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._cfg_path = os.path.join(self._tmp.name, "twitch_config.json")
        self._orig_cfg = server_config.CONFIG_FILE
        server_config.CONFIG_FILE = self._cfg_path
        server_config._CONFIG_CACHE["key"] = None
        server_config._CONFIG_CACHE["value"] = None

        self.shutdown_event = threading.Event()
        self.shutdown_calls = 0
        self.shutdown_lock = threading.Lock()

        def fake_shutdown():
            with self.shutdown_lock:
                self.shutdown_calls += 1
            self.shutdown_event.set()

        self.server = _SpoofedClientHTTPServer(
            ("127.0.0.1", 0), server_handler.UnifiedWidgetHandler
        )
        self.server.request_shutdown = fake_shutdown
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        server_config.CONFIG_FILE = self._orig_cfg
        server_config._CONFIG_CACHE["key"] = None
        server_config._CONFIG_CACHE["value"] = None
        self._tmp.cleanup()

    def _post(self, path, body=b"", headers=None, content_type="application/json"):
        req_headers = {}
        if content_type is not None:
            req_headers["Content-Type"] = content_type
        if headers:
            req_headers.update(headers)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("POST", path, body=body, headers=req_headers)
            resp = conn.getresponse()
            try:
                raw = resp.read()
                hdrs = {k.lower(): v for k, v in resp.getheaders()}
                return resp.status, hdrs, json.loads(raw.decode("utf-8"))
            finally:
                resp.close()
        finally:
            conn.close()

    def test_rejects_non_json_content_type_with_415(self):
        token = server_config.get_or_create_api_token()
        status, _, data = self._post(
            "/api/server/shutdown",
            headers={"X-Widget-Token": token},
            content_type=None,
        )
        self.assertEqual(status, 415)
        self.assertIn("error", data)
        self.assertEqual(self.shutdown_calls, 0)

    def test_rejects_without_token_from_localhost(self):
        status, _, data = self._post("/api/server/shutdown")
        self.assertEqual(status, 401)
        self.assertIn("error", data)
        self.assertEqual(self.shutdown_calls, 0)
        self.assertFalse(self.shutdown_event.is_set())

    def test_rejects_wrong_token(self):
        _ = server_config.get_or_create_api_token()
        status, _, data = self._post(
            "/api/server/shutdown", headers={"X-Widget-Token": "wrong-token"}
        )
        self.assertEqual(status, 401)
        self.assertIn("error", data)
        self.assertEqual(self.shutdown_calls, 0)

    def test_rejects_non_local_client_even_with_valid_token(self):
        token = server_config.get_or_create_api_token()
        for remote_addr in (
            ("203.0.113.50", 54321),
            ("::ffff:203.0.113.50", 54321),
            ("2001:db8::1", 54321),
        ):
            with self.subTest(client_address=remote_addr):
                self.server.override_client_address = remote_addr
                try:
                    status, _, data = self._post(
                        "/api/server/shutdown", headers={"X-Widget-Token": token}
                    )
                finally:
                    self.server.override_client_address = None
                self.assertEqual(status, 403)
                self.assertIn("error", data)
        self.assertEqual(self.shutdown_calls, 0)
        self.assertFalse(self.shutdown_event.is_set())

    def test_rejects_null_origin_and_cross_origin_regardless_of_token(self):
        token = server_config.get_or_create_api_token()
        status_null, _, _ = self._post(
            "/api/server/shutdown",
            headers={"X-Widget-Token": token, "Origin": "null"},
        )
        self.assertEqual(status_null, 403)

        status_cross_no_token, _, _ = self._post(
            "/api/server/shutdown",
            headers={"Origin": "https://evil.example"},
        )
        self.assertEqual(status_cross_no_token, 403)

        status_cross_with_token, _, _ = self._post(
            "/api/server/shutdown",
            headers={"X-Widget-Token": token, "Origin": "https://evil.example"},
        )
        self.assertEqual(status_cross_with_token, 403)

        status_multi_origin, _, _ = self._post(
            "/api/server/shutdown",
            headers={
                "X-Widget-Token": token,
                "Origin": f"http://127.0.0.1:{self.port}, https://evil.example",
            },
        )
        self.assertEqual(status_multi_origin, 403)
        self.assertEqual(self.shutdown_calls, 0)
        self.assertFalse(self.shutdown_event.is_set())

    def test_accepts_same_origin_with_valid_token(self):
        token = server_config.get_or_create_api_token()
        status, hdrs, data = self._post(
            "/api/server/shutdown",
            body=b"{}",
            headers={
                "X-Widget-Token": token,
                "Origin": f"http://127.0.0.1:{self.port}",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(data, {"status": "shutting_down"})
        self.assertEqual(hdrs.get("connection", "").lower(), "close")
        self.assertTrue(self.shutdown_event.wait(timeout=3.0))
        self.assertEqual(self.shutdown_calls, 1)

    def test_multiple_shutdown_requests_trigger_underlying_shutdown_only_once(self):
        token = server_config.get_or_create_api_token()
        target_httpd = mock.MagicMock()
        called_event = threading.Event()
        target_httpd.shutdown.side_effect = called_event.set
        self.server.request_shutdown = server_entry._make_shutdown_requester(target_httpd)

        status1, _, data1 = self._post(
            "/api/server/shutdown", headers={"X-Widget-Token": token}
        )
        self.assertEqual(status1, 200)
        self.assertEqual(data1, {"status": "shutting_down"})
        self.assertTrue(called_event.wait(timeout=3.0))

        status2, _, data2 = self._post(
            "/api/server/shutdown", headers={"X-Widget-Token": token}
        )
        self.assertEqual(status2, 200)
        self.assertEqual(data2, {"status": "shutting_down"})
        target_httpd.shutdown.assert_called_once()

    def test_returns_503_when_shutdown_callback_missing(self):
        token = server_config.get_or_create_api_token()
        self.server.request_shutdown = None
        status, _, data = self._post(
            "/api/server/shutdown", headers={"X-Widget-Token": token}
        )
        self.assertEqual(status, 503)
        self.assertIn("error", data)

    def test_authenticated_local_shutdown_accepts_empty_body_and_triggers_callback(self):
        token = server_config.get_or_create_api_token()
        status, hdrs, data = self._post(
            "/api/server/shutdown",
            body=b"",
            headers={"X-Widget-Token": token},
        )
        self.assertEqual(status, 200)
        self.assertEqual(data, {"status": "shutting_down"})
        self.assertEqual(hdrs.get("connection", "").lower(), "close")
        self.assertTrue(self.shutdown_event.wait(timeout=3.0))
        self.assertEqual(self.shutdown_calls, 1)

    def test_authenticated_shutdown_stops_real_server_subprocess_cleanly(self):
        port = _find_free_port()
        with tempfile.TemporaryDirectory() as tmp_data:
            env = os.environ.copy()
            env["OBS_WIDGETS_PORT"] = str(port)
            env["OBS_WIDGETS_DATA_DIR"] = tmp_data
            env.pop("OBS_WIDGETS_TLS_PORT", None)
            proc = subprocess.Popen(
                [sys.executable, "server.py"],
                cwd=REPO_ROOT,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            try:
                token = None
                deadline = time.monotonic() + 10.0
                while time.monotonic() < deadline:
                    if proc.poll() is not None:
                        out = proc.stdout.read() if proc.stdout else ""
                        self.fail(f"server.py exited prematurely ({proc.returncode}): {out}")
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1.0)
                    try:
                        conn.request("GET", "/api/auth/token")
                        resp = conn.getresponse()
                        try:
                            if resp.status == 200:
                                token = json.loads(resp.read().decode("utf-8"))["api_token"]
                                break
                        finally:
                            resp.close()
                    except Exception:
                        time.sleep(0.15)
                    finally:
                        conn.close()
                self.assertTrue(token, "server.py did not become ready")

                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
                try:
                    conn.request(
                        "POST",
                        "/api/server/shutdown",
                        body=b"{}",
                        headers={
                            "Content-Type": "application/json",
                            "X-Widget-Token": token,
                        },
                    )
                    resp = conn.getresponse()
                    try:
                        body = json.loads(resp.read().decode("utf-8"))
                        self.assertEqual(resp.status, 200)
                        self.assertEqual(body, {"status": "shutting_down"})
                    finally:
                        resp.close()
                finally:
                    conn.close()

                rc = proc.wait(timeout=10)
                self.assertEqual(rc, 0)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=2)
                if proc.stdout:
                    proc.stdout.close()


if __name__ == "__main__":
    unittest.main()

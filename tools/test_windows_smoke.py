#!/usr/bin/env python3
"""tools/windows_smoke.py の単体テストおよび非 Windows シミュレーション統合テスト (Issue #158)。

実行:
    python3 -m unittest tools/test_windows_smoke.py
"""

from __future__ import annotations

import ctypes
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import build_package  # noqa: E402
import windows_smoke  # noqa: E402


class TestWindowsSmokeHelpers(unittest.TestCase):
    def test_japanese_space_subpath_contains_japanese_and_spaces(self):
        text = str(windows_smoke.JAPANESE_SPACE_SUBPATH)
        self.assertIn(" ", text)
        self.assertTrue(any(ord(ch) > 127 for ch in text))

    def test_build_clean_server_env_strips_host_python_and_sets_port_and_owner(self):
        base = {
            "PATH": "/usr/bin",
            "PythonPath": "/host/site-packages",
            "pythonhome": "/host/python",
            "PYTHONSTARTUP": "/host/startup.py",
            "PYTHONUSERBASE": "/host/userbase",
            "OBS_WIDGETS_PORT": "9999",
            "obs_widgets_owner_pid": "111",
            "OBS_WIDGETS_DATA_DIR": "/other/data",
        }
        env_no_owner = windows_smoke.build_clean_server_env(18080, base_env=base)
        for stripped in (
            "PythonPath",
            "PYTHONPATH",
            "pythonhome",
            "PYTHONHOME",
            "PYTHONSTARTUP",
            "PYTHONUSERBASE",
            "obs_widgets_owner_pid",
            "OBS_WIDGETS_OWNER_PID",
            "OBS_WIDGETS_DATA_DIR",
        ):
            self.assertNotIn(stripped, env_no_owner)
        self.assertEqual(env_no_owner["OBS_WIDGETS_PORT"], "18080")
        self.assertEqual(env_no_owner["PATH"], "/usr/bin")

        env_with_owner = windows_smoke.build_clean_server_env(
            18081,
            owner_pid=4242,
            data_dir="/tmp/smoke_data",
            base_env=base,
        )
        self.assertEqual(env_with_owner["OBS_WIDGETS_PORT"], "18081")
        self.assertEqual(env_with_owner["OBS_WIDGETS_OWNER_PID"], "4242")
        self.assertEqual(env_with_owner["OBS_WIDGETS_DATA_DIR"], "/tmp/smoke_data")

        env_no_port = windows_smoke.build_clean_server_env(None, base_env=base)
        self.assertNotIn("OBS_WIDGETS_PORT", env_no_port)
        self.assertEqual(env_no_port["PATH"], "/usr/bin")

    def test_spawn_server_process_windows_windowless_does_not_inherit_stdio(self):
        """Windows pythonw.exe 起動時に stdin/stdout/stderr が全て未指定かつ close_fds=True であること。"""
        fake_popen = mock.Mock()
        with (
            mock.patch.object(windows_smoke, "_is_windows", return_value=True),
            mock.patch.object(windows_smoke.subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True),
            mock.patch.object(windows_smoke.subprocess, "Popen", return_value=fake_popen) as mock_popen,
        ):
            proc = windows_smoke.spawn_server_process(
                Path("C:/pkg/python/pythonw.exe"),
                Path("C:/pkg/server.py"),
                cwd=Path("C:/pkg"),
                env={"OBS_WIDGETS_PORT": "18080"},
                windowless=True,
            )
        self.assertIs(proc, fake_popen)
        _, kwargs = mock_popen.call_args
        # stdin/stdout/stderr のいずれか 1 つでも渡すと Windows Popen が STARTF_USESTDHANDLES を立て
        # 残り 2 つに親の標準ハンドルを継承してしまい server.py の server.log リダイレクトが発動しない
        self.assertNotIn("stdin", kwargs)
        self.assertNotIn("stdout", kwargs)
        self.assertNotIn("stderr", kwargs)
        self.assertTrue(kwargs.get("close_fds"))
        self.assertEqual(kwargs.get("creationflags"), 0x08000000)

    def test_spawn_server_process_windows_non_windowless_and_posix_use_devnull(self):
        fake_popen = mock.Mock()
        with (
            mock.patch.object(windows_smoke, "_is_windows", return_value=True),
            mock.patch.object(windows_smoke.subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True),
            mock.patch.object(windows_smoke.subprocess, "Popen", return_value=fake_popen) as mock_popen,
        ):
            windows_smoke.spawn_server_process(
                Path("C:/pkg/python/python.exe"),
                Path("C:/pkg/server.py"),
                cwd=Path("C:/pkg"),
                env={"OBS_WIDGETS_PORT": "18080"},
                windowless=False,
            )
        _, kw_win = mock_popen.call_args
        self.assertEqual(kw_win.get("stdin"), subprocess.DEVNULL)
        self.assertEqual(kw_win.get("stdout"), subprocess.DEVNULL)
        self.assertEqual(kw_win.get("stderr"), subprocess.DEVNULL)
        self.assertEqual(kw_win.get("creationflags"), 0x08000000)

        with (
            mock.patch.object(windows_smoke, "_is_windows", return_value=False),
            mock.patch.object(windows_smoke.subprocess, "Popen", return_value=fake_popen) as mock_popen_posix,
        ):
            windows_smoke.spawn_server_process(
                Path("/usr/bin/python3"),
                Path("/pkg/server.py"),
                cwd=Path("/pkg"),
                env={"OBS_WIDGETS_PORT": "18080"},
                windowless=True,
            )
        _, kw_posix = mock_popen_posix.call_args
        self.assertEqual(kw_posix.get("stdin"), subprocess.DEVNULL)
        self.assertEqual(kw_posix.get("stdout"), subprocess.DEVNULL)
        self.assertEqual(kw_posix.get("stderr"), subprocess.DEVNULL)
        self.assertNotIn("creationflags", kw_posix)

    def test_is_port_free_detects_bound_and_unbound_ports(self):
        port = windows_smoke.find_free_port()
        self.assertTrue(windows_smoke.is_port_free(port))
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind(("127.0.0.1", port))
            # Windows (Winsock) は listen(1) のバックログ上限を厳密に適用するため、
            # accept() せずに 2 回連続で connect_ex すると 2 回目がキュー満杯で失敗する。
            srv.listen(8)
            self.assertFalse(windows_smoke.is_port_free(port))
            with mock.patch.object(windows_smoke, "_is_windows", return_value=True):
                self.assertFalse(windows_smoke.is_port_free(port))
        self.assertTrue(windows_smoke.is_port_free(port))
        with mock.patch.object(windows_smoke, "_is_windows", return_value=True):
            self.assertTrue(windows_smoke.is_port_free(port))

    def test_is_process_alive_for_self_and_invalid_pids(self):
        self.assertTrue(windows_smoke.is_process_alive(os.getpid()))
        for bad in (0, -1, False, True):
            self.assertFalse(windows_smoke.is_process_alive(bad))

    def test_is_process_alive_windows_ctypes_branches(self):
        class FakeKernel32:
            def __init__(self, handle, exit_ok, exit_code):
                self._handle = handle
                self._exit_ok = exit_ok
                self._exit_code = exit_code
                self.closed = []
                self.OpenProcess = mock.Mock(return_value=handle)
                self.GetExitCodeProcess = mock.Mock(side_effect=self._get_exit)
                self.CloseHandle = mock.Mock(side_effect=lambda h: self.closed.append(h) or 1)

            def _get_exit(self, _handle, out_ptr):
                if self._exit_ok:
                    out_ptr._obj.value = self._exit_code
                    return 1
                return 0

        # 1. STILL_ACTIVE (259) -> alive
        k_alive = FakeKernel32(handle=1234, exit_ok=True, exit_code=windows_smoke._WIN_STILL_ACTIVE)
        with (
            mock.patch.object(windows_smoke, "_is_windows", return_value=True),
            mock.patch.object(windows_smoke.ctypes, "WinDLL", return_value=k_alive, create=True),
        ):
            self.assertTrue(windows_smoke.is_process_alive(9999))
        self.assertEqual(k_alive.closed, [1234])

        # 2. Exited (code 0) -> not alive
        k_dead = FakeKernel32(handle=5678, exit_ok=True, exit_code=0)
        with (
            mock.patch.object(windows_smoke, "_is_windows", return_value=True),
            mock.patch.object(windows_smoke.ctypes, "WinDLL", return_value=k_dead, create=True),
        ):
            self.assertFalse(windows_smoke.is_process_alive(9999))
        self.assertEqual(k_dead.closed, [5678])

        # 3. OpenProcess fails with ERROR_ACCESS_DENIED (5) -> alive; other error -> not alive
        k_no_handle = FakeKernel32(handle=0, exit_ok=False, exit_code=0)
        with (
            mock.patch.object(windows_smoke, "_is_windows", return_value=True),
            mock.patch.object(windows_smoke.ctypes, "WinDLL", return_value=k_no_handle, create=True),
            mock.patch.object(windows_smoke.ctypes, "get_last_error", return_value=5, create=True),
        ):
            self.assertTrue(windows_smoke.is_process_alive(9999))
        with (
            mock.patch.object(windows_smoke, "_is_windows", return_value=True),
            mock.patch.object(windows_smoke.ctypes, "WinDLL", return_value=k_no_handle, create=True),
            mock.patch.object(windows_smoke.ctypes, "get_last_error", return_value=87, create=True),
        ):
            self.assertFalse(windows_smoke.is_process_alive(9999))

        # 4. GetExitCodeProcess fails with ERROR_ACCESS_DENIED vs other error
        k_fail_exit = FakeKernel32(handle=777, exit_ok=False, exit_code=0)
        with (
            mock.patch.object(windows_smoke, "_is_windows", return_value=True),
            mock.patch.object(windows_smoke.ctypes, "WinDLL", return_value=k_fail_exit, create=True),
            mock.patch.object(windows_smoke.ctypes, "get_last_error", return_value=5, create=True),
        ):
            self.assertTrue(windows_smoke.is_process_alive(9999))
        with (
            mock.patch.object(windows_smoke, "_is_windows", return_value=True),
            mock.patch.object(windows_smoke.ctypes, "WinDLL", return_value=k_fail_exit, create=True),
            mock.patch.object(windows_smoke.ctypes, "get_last_error", return_value=6, create=True),
        ):
            self.assertFalse(windows_smoke.is_process_alive(9999))

        # 5. WinDLL unavailable -> False
        with (
            mock.patch.object(windows_smoke, "_is_windows", return_value=True),
            mock.patch.object(windows_smoke.ctypes, "WinDLL", None, create=True),
        ):
            self.assertFalse(windows_smoke.is_process_alive(9999))

    def test_shutdown_server_via_api_error_paths(self):
        # 1. 未認証 shutdown が 401 以外を返したら失敗
        with mock.patch.object(windows_smoke, "http_request", return_value=(200, {}, b"{}")):
            with self.assertRaises(RuntimeError):
                windows_smoke.shutdown_server_via_api(18080)

        # 2. /api/auth/token が空トークンを返したら失敗
        with mock.patch.object(
            windows_smoke,
            "http_request",
            side_effect=[
                (401, {}, b"{}"),
                (200, {}, json.dumps({"api_token": ""}).encode("utf-8")),
            ],
        ):
            with self.assertRaises(RuntimeError):
                windows_smoke.shutdown_server_via_api(18080)

        # 3. 認証済み shutdown が 500 を返したら失敗
        with mock.patch.object(
            windows_smoke,
            "http_request",
            side_effect=[
                (401, {}, b"{}"),
                (200, {}, json.dumps({"api_token": "tok123"}).encode("utf-8")),
                (500, {}, b"err"),
            ],
        ):
            with self.assertRaises(RuntimeError):
                windows_smoke.shutdown_server_via_api(18080)

    def test_wait_for_admin_ready_handles_premature_exit_and_timeout(self):
        exited = mock.Mock()
        exited.poll.return_value = 1
        with self.assertRaises(RuntimeError):
            windows_smoke.wait_for_admin_ready(18080, exited, timeout=0.5)

        running = mock.Mock()
        running.poll.return_value = None
        with mock.patch.object(windows_smoke, "http_request", side_effect=OSError("refused")):
            with self.assertRaises(RuntimeError):
                windows_smoke.wait_for_admin_ready(18080, running, timeout=0.1)

    def test_remove_tree_with_retry_handles_transient_and_persistent_locks(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "locked"
            target.mkdir()
            (target / "a.txt").write_text("x", encoding="utf-8")

            real_rmtree = windows_smoke.shutil.rmtree
            attempts = {"n": 0}

            def flaky_rmtree(path):
                attempts["n"] += 1
                if attempts["n"] == 1:
                    raise PermissionError("file in use")
                return real_rmtree(path)

            with (
                mock.patch.object(windows_smoke.shutil, "rmtree", side_effect=flaky_rmtree),
                mock.patch.object(windows_smoke.time, "sleep"),
            ):
                windows_smoke._remove_tree_with_retry(target, timeout=1.0)
            self.assertFalse(target.exists())
            self.assertEqual(attempts["n"], 2)

            stuck = Path(tmp) / "stuck"
            stuck.mkdir()
            with (
                mock.patch.object(windows_smoke.shutil, "rmtree", side_effect=PermissionError("still locked")),
                mock.patch.object(windows_smoke.time, "sleep"),
            ):
                with self.assertRaises(RuntimeError):
                    windows_smoke._remove_tree_with_retry(stuck, timeout=0.01)

    def test_bundled_python_mode_verifies_server_log_generation_on_windows(self):
        """Windows 同梱 pythonw.exe モードで OBS_WIDGETS_DATA_DIR/logs/server.log 不在/空は失敗し、非空なら通過する。"""
        with tempfile.TemporaryDirectory() as tmp:
            zip_path = Path(tmp) / "obs-widgets-v0.0.1-win64.zip"
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("obs-widgets/server.py", b"print('ok')\n")
                zf.writestr("obs-widgets/obs_widgets_launcher.lua", b"-- lua\n")
                zf.writestr("obs-widgets/Admin/index.html", b"<html></html>\n")
                zf.writestr("obs-widgets/python/pythonw.exe", b"MZ")
                zf.writestr("obs-widgets/python/python.exe", b"MZ")

            def make_fake_proc(pid):
                p = mock.Mock()
                p.pid = pid
                p.poll.return_value = None
                p.wait.return_value = 0
                p.returncode = 0
                return p

            admin_html = "<html>配信ウィジェット 管理画面 widget-cards-grid</html>".encode("utf-8")

            # 1. server.log が未生成なら失敗
            with (
                mock.patch.object(windows_smoke, "_is_windows", return_value=True),
                mock.patch.object(windows_smoke, "spawn_server_process", return_value=make_fake_proc(101)),
                mock.patch.object(windows_smoke, "wait_for_admin_ready", return_value=(200, {}, admin_html)),
                mock.patch.object(windows_smoke, "verify_admin_and_endpoints"),
                redirect_stdout(io.StringIO()),
            ):
                with self.assertRaises(RuntimeError) as ctx:
                    windows_smoke.run_windows_smoke(zip_path)
            self.assertIn("server.log", str(ctx.exception))

            # 2. server.log が 0 バイトなら失敗
            def spawn_writing_empty_log(python_exe, server_py, *, cwd, env, windowless=True):
                self.assertIn("OBS_WIDGETS_DATA_DIR", env)
                log_path = Path(env["OBS_WIDGETS_DATA_DIR"]) / "logs" / "server.log"
                log_path.parent.mkdir(parents=True, exist_ok=True)
                log_path.write_bytes(b"")
                return make_fake_proc(102)

            with (
                mock.patch.object(windows_smoke, "_is_windows", return_value=True),
                mock.patch.object(windows_smoke, "spawn_server_process", side_effect=spawn_writing_empty_log),
                mock.patch.object(windows_smoke, "wait_for_admin_ready", return_value=(200, {}, admin_html)),
                mock.patch.object(windows_smoke, "verify_admin_and_endpoints"),
                redirect_stdout(io.StringIO()),
                redirect_stderr(io.StringIO()),
            ):
                with self.assertRaises(RuntimeError) as ctx_empty:
                    windows_smoke.run_windows_smoke(zip_path)
            self.assertIn("server.log", str(ctx_empty.exception))

            # 3. server.log が OBS_WIDGETS_DATA_DIR 配下へ生成されていれば通過
            def spawn_writing_log(python_exe, server_py, *, cwd, env, windowless=True):
                self.assertTrue(windowless)
                self.assertEqual(python_exe.name, "pythonw.exe")
                self.assertIn("OBS_WIDGETS_DATA_DIR", env)
                log_path = Path(env["OBS_WIDGETS_DATA_DIR"]) / "logs" / "server.log"
                log_path.parent.mkdir(parents=True, exist_ok=True)
                log_path.write_text("Unified Server running on 127.0.0.1\n", encoding="utf-8")
                return make_fake_proc(202)

            owner_proc = make_fake_proc(303)
            with (
                mock.patch.object(windows_smoke, "_is_windows", return_value=True),
                mock.patch.object(windows_smoke, "spawn_server_process", side_effect=spawn_writing_log),
                mock.patch.object(windows_smoke.subprocess, "Popen", return_value=owner_proc),
                mock.patch.object(windows_smoke, "wait_for_admin_ready", return_value=(200, {}, admin_html)),
                mock.patch.object(windows_smoke, "verify_admin_and_endpoints"),
                mock.patch.object(windows_smoke, "shutdown_server_via_api"),
                mock.patch.object(windows_smoke, "wait_for_port_free", return_value=True),
                mock.patch.object(windows_smoke, "is_process_alive", return_value=False),
                mock.patch.object(windows_smoke.time, "sleep"),
                redirect_stdout(io.StringIO()),
            ):
                res = windows_smoke.run_windows_smoke(zip_path)
            self.assertTrue(res["ok"])
            self.assertTrue(res["bundled_python"])

    def test_run_windows_smoke_rejects_missing_zip_and_missing_override_exe(self):
        with self.assertRaises(RuntimeError):
            windows_smoke.run_windows_smoke(
                Path("/nonexistent/obs-widgets-v0.0.0-win64.zip"),
                pythonw_override=Path(sys.executable),
                python_override=Path(sys.executable),
            )
        with tempfile.TemporaryDirectory() as tmp:
            zip_path = Path(tmp) / "pkg.zip"
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("pkg/server.py", b"print('ok')\n")
                zf.writestr("pkg/obs_widgets_launcher.lua", b"-- lua\n")
                zf.writestr("pkg/Admin/index.html", b"<html></html>\n")
            with self.assertRaises(RuntimeError):
                windows_smoke.run_windows_smoke(
                    zip_path,
                    pythonw_override=Path(tmp) / "no_such_pythonw",
                    python_override=Path(tmp) / "no_such_python",
                )

    def test_main_cli_handles_success_and_failure(self):
        err_buf = io.StringIO()
        with redirect_stderr(err_buf):
            rc_fail = windows_smoke.main(["--zip", "/nonexistent/missing.zip"])
        self.assertEqual(rc_fail, 1)
        self.assertIn("FAILED:", err_buf.getvalue())

        out_buf = io.StringIO()
        with (
            mock.patch.object(windows_smoke, "run_windows_smoke", return_value={"ok": True}),
            redirect_stdout(out_buf),
        ):
            rc_ok = windows_smoke.main(["--zip", "dummy.zip"])
        self.assertEqual(rc_ok, 0)
        self.assertIn("PASS:", out_buf.getvalue())

    def test_bundled_python_mode_fails_closed_on_non_windows(self):
        if os.name == "nt":
            self.skipTest("non-Windows guard test")
        with tempfile.TemporaryDirectory() as tmp:
            dummy_zip = Path(tmp) / "dummy.zip"
            dummy_zip.write_bytes(b"PK\x05\x06" + b"\x00" * 18)
            with self.assertRaises(RuntimeError):
                windows_smoke.run_windows_smoke(dummy_zip)


class TestWindowsSmokeSimulatedEndToEnd(unittest.TestCase):
    def test_end_to_end_japanese_space_path_admin_shutdown_watchdog_non_retention(self):
        """obs-widgets ZIP を実ビルドし、日本語空白パス・/Admin/・認証停止・watchdog・非残留を通し検証する。"""
        with tempfile.TemporaryDirectory(prefix="obs_test_win_smoke_") as tmp:
            out_dir = Path(tmp) / "dist"
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = build_package.main(["obs-widgets", "0.0.1", "--out", str(out_dir)])
            self.assertEqual(rc, 0)
            zip_path = out_dir / "obs-widgets-v0.0.1.zip"
            self.assertTrue(zip_path.is_file())

            smoke_out = io.StringIO()
            with redirect_stdout(smoke_out):
                result = windows_smoke.run_windows_smoke(
                    zip_path,
                    pythonw_override=Path(sys.executable),
                    python_override=Path(sys.executable),
                    startup_timeout=15.0,
                    shutdown_timeout=10.0,
                    watchdog_timeout=15.0,
                )
            self.assertTrue(result["ok"])
            self.assertEqual(result["shutdown_exit_code"], 0)
            self.assertEqual(result["watchdog_exit_code"], 0)
            self.assertEqual(result["pkg_root_name"], "obs-widgets")
            self.assertGreater(result["extracted_files"], 50)
            self.assertTrue(windows_smoke.is_port_free(int(result["port_shutdown"])))
            self.assertTrue(windows_smoke.is_port_free(int(result["port_watchdog"])))


if __name__ == "__main__":
    unittest.main(verbosity=2)

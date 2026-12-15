#!/usr/bin/env python3
"""tools/windows_smoke.py の単体テストおよび非 Windows シミュレーション統合テスト (Issue #158)。

実行:
    python3 -m unittest tools/test_windows_smoke.py
"""

from __future__ import annotations

import io
import os
import socket
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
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
            "PYTHONPATH": "/host/site-packages",
            "PYTHONHOME": "/host/python",
            "OBS_WIDGETS_PORT": "9999",
            "OBS_WIDGETS_OWNER_PID": "111",
            "OBS_WIDGETS_DATA_DIR": "/other/data",
        }
        env_no_owner = windows_smoke.build_clean_server_env(18080, base_env=base)
        self.assertNotIn("PYTHONPATH", env_no_owner)
        self.assertNotIn("PYTHONHOME", env_no_owner)
        self.assertNotIn("OBS_WIDGETS_OWNER_PID", env_no_owner)
        self.assertNotIn("OBS_WIDGETS_DATA_DIR", env_no_owner)
        self.assertEqual(env_no_owner["OBS_WIDGETS_PORT"], "18080")
        self.assertEqual(env_no_owner["PATH"], "/usr/bin")

        env_with_owner = windows_smoke.build_clean_server_env(18081, owner_pid=4242, base_env=base)
        self.assertEqual(env_with_owner["OBS_WIDGETS_PORT"], "18081")
        self.assertEqual(env_with_owner["OBS_WIDGETS_OWNER_PID"], "4242")

    def test_is_port_free_detects_bound_and_unbound_ports(self):
        port = windows_smoke.find_free_port()
        self.assertTrue(windows_smoke.is_port_free(port))
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind(("127.0.0.1", port))
            srv.listen(1)
            self.assertFalse(windows_smoke.is_port_free(port))
        self.assertTrue(windows_smoke.is_port_free(port))

    def test_is_process_alive_for_self_and_invalid_pids(self):
        self.assertTrue(windows_smoke.is_process_alive(os.getpid()))
        for bad in (0, -1, False, True):
            self.assertFalse(windows_smoke.is_process_alive(bad))

    def test_run_windows_smoke_rejects_missing_zip(self):
        with self.assertRaises(RuntimeError):
            windows_smoke.run_windows_smoke(
                Path("/nonexistent/obs-widgets-v0.0.0-win64.zip"),
                pythonw_override=Path(sys.executable),
                python_override=Path(sys.executable),
            )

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
            self.assertEqual(result["pkg_root_name"], "obs-widgets-v0.0.1")
            self.assertGreater(result["extracted_files"], 50)
            self.assertTrue(windows_smoke.is_port_free(int(result["port_shutdown"])))
            self.assertTrue(windows_smoke.is_port_free(int(result["port_watchdog"])))


if __name__ == "__main__":
    unittest.main(verbosity=2)

"""server/updater_apply.py および更新 API 3 重認可ガードのテスト (Issue #231 Phase 2)。"""

from __future__ import annotations

import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

from server import config as server_config
from server import handler as server_handler
from server import updater
from server import updater_apply
from server import version as server_version

_MINI_SERVER_TEMPLATE = """import json, os, sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

APP_VERSION = {version!r}
BROKEN = {broken!r}

if BROKEN:
    sys.exit(2)

class H(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass
    def do_GET(self):
        if self.path == "/api/config":
            body = json.dumps({{
                "status": "ok",
                "app_version": APP_VERSION,
                "owner_pid": os.environ.get("OBS_WIDGETS_OWNER_PID", ""),
                "data_dir": os.environ.get("OBS_WIDGETS_DATA_DIR", ""),
            }}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

port = int(os.environ.get("OBS_WIDGETS_PORT", "0"))
srv = ThreadingHTTPServer(("127.0.0.1", port), H)
srv.serve_forever()
"""


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _create_mini_app(root: str, version: str, *, broken: bool = False) -> str:
    os.makedirs(os.path.join(root, "server"), exist_ok=True)
    with open(os.path.join(root, "server.py"), "w", encoding="utf-8") as fh:
        fh.write(_MINI_SERVER_TEMPLATE.format(version=version, broken=broken))
    with open(os.path.join(root, "obs_widgets_launcher.lua"), "w", encoding="utf-8") as fh:
        fh.write(f"-- launcher v{version}\n")
    with open(os.path.join(root, "server", "__init__.py"), "w", encoding="utf-8") as fh:
        fh.write("")
    with open(os.path.join(root, "server", "version.py"), "w", encoding="utf-8") as fh:
        fh.write(f"DEFAULT_APP_VERSION = {version!r}\n")
    with open(os.path.join(root, "server", "config.py"), "w", encoding="utf-8") as fh:
        fh.write("OK = True\n")
    with open(os.path.join(root, "server", "handler.py"), "w", encoding="utf-8") as fh:
        fh.write("OK = True\n")
    with open(os.path.join(root, server_version.PACKAGE_MARKER_FILENAME), "w", encoding="utf-8") as fh:
        json.dump({"package": "obs-widgets", "version": version}, fh)
    return root


def _stop_pid_if_alive(pid: int | None) -> None:
    if not pid or pid <= 0:
        return
    try:
        os.kill(pid, 15)
    except OSError:
        pass


class _TrackingServerStarter:
    """起動した実サブプロセスをテスト終了時に確実に停止させるラッパー。"""

    def __init__(self) -> None:
        self.procs: list[subprocess.Popen] = []

    def __call__(self, job: dict):
        proc = updater_apply.start_server_process(job)
        self.procs.append(proc)
        return proc

    def cleanup(self) -> None:
        for proc in self.procs:
            updater_apply.stop_server_process(proc, timeout_sec=3.0)


class TestUpdaterApplyHelper(unittest.TestCase):
    def test_normal_update_with_japanese_space_path_preserves_user_files_and_prunes(self):
        starter = _TrackingServerStarter()
        self.addCleanup(starter.cleanup)
        with tempfile.TemporaryDirectory() as tmp:
            install_dir = _create_mini_app(os.path.join(tmp, "テスト 環境", "obs-widgets"), "1.3.1")
            with open(os.path.join(install_dir, "user_memo.txt"), "w", encoding="utf-8") as fh:
                fh.write("do not touch")
            os.makedirs(os.path.join(install_dir, "data"), exist_ok=True)
            with open(os.path.join(install_dir, "data", "legacy.txt"), "w", encoding="utf-8") as fh:
                fh.write("legacy keep")

            data_dir = os.path.join(tmp, "テスト データ", "OBS_Widgets", "data")
            os.makedirs(data_dir, exist_ok=True)
            with open(os.path.join(data_dir, "twitch_config.json"), "w", encoding="utf-8") as fh:
                json.dump({"channel_name": "test_ch"}, fh)

            dirs = updater.resolve_updater_dirs(install_dir, data_dir)
            # Pre-create 2 older backups so completion prunes to 2 generations total (3 -> 2)
            for idx, ver in enumerate(("1.1.0", "1.2.0")):
                bdir = os.path.join(dirs["backups_dir"], f"v{ver}_old_{idx}")
                os.makedirs(os.path.join(bdir, "app"), exist_ok=True)
                with open(os.path.join(bdir, updater_apply.BACKUP_META_FILENAME), "w", encoding="utf-8") as fh:
                    json.dump({"from_version": ver, "created_epoch": 100.0 + idx}, fh)

            staging_dir = os.path.join(dirs["staging_dir"], "v1.4.0_tx1")
            staging_app_dir = _create_mini_app(os.path.join(staging_dir, "obs-widgets"), "1.4.0")

            port = _find_free_port()
            job = {
                "mode": "apply",
                "tx_id": "tx1",
                "from_version": "1.3.1",
                "to_version": "1.4.0",
                "install_dir": install_dir,
                "data_dir": data_dir,
                "updater_dir": dirs["updater_dir"],
                "backups_dir": dirs["backups_dir"],
                "staging_dir": staging_dir,
                "staging_app_dir": staging_app_dir,
                "temp_runtime_dir": "",
                "server_python_exe": sys.executable,
                "port": port,
                "old_server_pid": None,
                "owner_pid": os.getpid(),
                "lock_wait_timeout_sec": 3.0,
                "health_timeout_sec": 8.0,
                "max_backup_generations": 2,
            }

            result = updater_apply.run_apply_job(job, start_server_fn=starter)
            self.assertEqual(result["phase"], "completed")
            self.assertTrue(result["endroll_recopy_notice"])
            self.assertTrue(result["launcher_changed"])
            self.assertEqual(server_version.resolve_app_version(install_dir), "1.4.0")

            # Verify live /api/config reflects v1.4.0 and preserved OWNER_PID / DATA_DIR
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            try:
                conn.request("GET", "/api/config")
                resp = conn.getresponse()
                cfg = json.loads(resp.read().decode("utf-8"))
                resp.close()
            finally:
                conn.close()
            self.assertEqual(resp.status, 200)
            self.assertEqual(cfg["app_version"], "1.4.0")
            self.assertEqual(cfg["owner_pid"], str(os.getpid()))
            self.assertEqual(cfg["data_dir"], data_dir)

            # User file and legacy data preserved
            with open(os.path.join(install_dir, "user_memo.txt"), "r", encoding="utf-8") as fh:
                self.assertEqual(fh.read(), "do not touch")
            with open(os.path.join(install_dir, "data", "legacy.txt"), "r", encoding="utf-8") as fh:
                self.assertEqual(fh.read(), "legacy keep")

            # Backup pruned to 2 generations and config snapshot created
            backups = updater.list_valid_backups(dirs["backups_dir"])
            self.assertEqual(len(backups), 2)
            self.assertEqual(backups[0]["from_version"], "1.3.1")
            self.assertEqual(backups[1]["from_version"], "1.2.0")
            self.assertTrue(os.path.isfile(os.path.join(backups[0]["path"], "config_snapshot", "twitch_config.json")))
            self.assertFalse(os.path.exists(dirs["lock_file"]))

    def test_mid_replacement_failure_auto_rolls_back(self):
        starter = _TrackingServerStarter()
        self.addCleanup(starter.cleanup)
        with tempfile.TemporaryDirectory() as tmp:
            install_dir = _create_mini_app(os.path.join(tmp, "obs-widgets"), "1.3.1")
            data_dir = os.path.join(tmp, "AppSupport", "OBS_Widgets", "data")
            os.makedirs(data_dir, exist_ok=True)
            dirs = updater.resolve_updater_dirs(install_dir, data_dir)
            staging_dir = os.path.join(dirs["staging_dir"], "v1.4.0_tx2")
            staging_app_dir = _create_mini_app(os.path.join(staging_dir, "obs-widgets"), "1.4.0")
            port = _find_free_port()

            def _boom(*args, **kwargs):
                # Corrupt one file mid-way to verify full restore
                with open(os.path.join(install_dir, "obs_widgets_launcher.lua"), "w", encoding="utf-8") as fh:
                    fh.write("-- half-written\n")
                raise OSError("disk error mid replace")

            job = {
                "mode": "apply",
                "tx_id": "tx2",
                "from_version": "1.3.1",
                "to_version": "1.4.0",
                "install_dir": install_dir,
                "data_dir": data_dir,
                "updater_dir": dirs["updater_dir"],
                "backups_dir": dirs["backups_dir"],
                "staging_dir": staging_dir,
                "staging_app_dir": staging_app_dir,
                "server_python_exe": sys.executable,
                "port": port,
                "old_server_pid": None,
                "owner_pid": os.getpid(),
                "health_timeout_sec": 8.0,
            }
            result = updater_apply.run_apply_job(job, apply_fn=_boom, start_server_fn=starter)
            self.assertEqual(result["phase"], "rolled_back")
            self.assertEqual(result["error_code"], "replace_failed")
            self.assertEqual(server_version.resolve_app_version(install_dir), "1.3.1")
            with open(os.path.join(install_dir, "obs_widgets_launcher.lua"), "r", encoding="utf-8") as fh:
                self.assertEqual(fh.read(), "-- launcher v1.3.1\n")

    def test_health_check_failure_auto_rolls_back_to_working_server(self):
        starter = _TrackingServerStarter()
        self.addCleanup(starter.cleanup)
        with tempfile.TemporaryDirectory() as tmp:
            install_dir = _create_mini_app(os.path.join(tmp, "obs-widgets"), "1.3.1", broken=False)
            data_dir = os.path.join(tmp, "AppSupport", "OBS_Widgets", "data")
            os.makedirs(data_dir, exist_ok=True)
            dirs = updater.resolve_updater_dirs(install_dir, data_dir)
            staging_dir = os.path.join(dirs["staging_dir"], "v1.4.0_tx3")
            staging_app_dir = _create_mini_app(os.path.join(staging_dir, "obs-widgets"), "1.4.0", broken=True)
            port = _find_free_port()

            job = {
                "mode": "apply",
                "tx_id": "tx3",
                "from_version": "1.3.1",
                "to_version": "1.4.0",
                "install_dir": install_dir,
                "data_dir": data_dir,
                "updater_dir": dirs["updater_dir"],
                "backups_dir": dirs["backups_dir"],
                "staging_dir": staging_dir,
                "staging_app_dir": staging_app_dir,
                "server_python_exe": sys.executable,
                "port": port,
                "old_server_pid": None,
                "owner_pid": os.getpid(),
                "health_timeout_sec": 6.0,
            }
            result = updater_apply.run_apply_job(job, start_server_fn=starter)
            self.assertEqual(result["phase"], "rolled_back")
            self.assertEqual(result["error_code"], "health_check_failed")
            self.assertEqual(server_version.resolve_app_version(install_dir), "1.3.1")
            self.assertTrue(os.path.isdir(result["backup_dir"]))

            # Old v1.3.1 server is alive and serving
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            try:
                conn.request("GET", "/api/config")
                resp = conn.getresponse()
                cfg = json.loads(resp.read().decode("utf-8"))
                resp.close()
            finally:
                conn.close()
            self.assertEqual(resp.status, 200)
            self.assertEqual(cfg["app_version"], "1.3.1")

    def test_rollback_failure_preserves_backup_and_recovery_info(self):
        with tempfile.TemporaryDirectory() as tmp:
            install_dir = _create_mini_app(os.path.join(tmp, "obs-widgets"), "1.3.1")
            data_dir = os.path.join(tmp, "AppSupport", "OBS_Widgets", "data")
            os.makedirs(data_dir, exist_ok=True)
            dirs = updater.resolve_updater_dirs(install_dir, data_dir)
            staging_dir = os.path.join(dirs["staging_dir"], "v1.4.0_tx4")
            staging_app_dir = _create_mini_app(os.path.join(staging_dir, "obs-widgets"), "1.4.0")

            def _fail_apply(*args, **kwargs):
                raise PermissionError("replace denied")

            def _fail_restore(*args, **kwargs):
                raise PermissionError("restore denied")

            job = {
                "mode": "apply",
                "tx_id": "tx4",
                "from_version": "1.3.1",
                "to_version": "1.4.0",
                "install_dir": install_dir,
                "data_dir": data_dir,
                "updater_dir": dirs["updater_dir"],
                "backups_dir": dirs["backups_dir"],
                "staging_dir": staging_dir,
                "staging_app_dir": staging_app_dir,
                "server_python_exe": sys.executable,
                "port": _find_free_port(),
                "old_server_pid": None,
                "owner_pid": os.getpid(),
            }
            result = updater_apply.run_apply_job(job, apply_fn=_fail_apply, restore_fn=_fail_restore)
            self.assertEqual(result["phase"], "rollback_failed")
            self.assertTrue(os.path.isdir(result["backup_dir"]))
            self.assertTrue(os.path.isdir(os.path.join(result["backup_dir"], "app")))
            self.assertTrue(os.path.isdir(install_dir))
            self.assertIn(result["backup_dir"], result["recovery_instructions"])

    def test_owner_exits_during_update_skips_orphan_server_spawn(self):
        spawned = []
        with tempfile.TemporaryDirectory() as tmp:
            install_dir = _create_mini_app(os.path.join(tmp, "obs-widgets"), "1.3.1")
            data_dir = os.path.join(tmp, "AppSupport", "OBS_Widgets", "data")
            os.makedirs(data_dir, exist_ok=True)
            dirs = updater.resolve_updater_dirs(install_dir, data_dir)
            staging_dir = os.path.join(dirs["staging_dir"], "v1.4.0_tx5")
            staging_app_dir = _create_mini_app(os.path.join(staging_dir, "obs-widgets"), "1.4.0")

            job = {
                "mode": "apply",
                "tx_id": "tx5",
                "from_version": "1.3.1",
                "to_version": "1.4.0",
                "install_dir": install_dir,
                "data_dir": data_dir,
                "updater_dir": dirs["updater_dir"],
                "backups_dir": dirs["backups_dir"],
                "staging_dir": staging_dir,
                "staging_app_dir": staging_app_dir,
                "server_python_exe": sys.executable,
                "port": _find_free_port(),
                "old_server_pid": None,
                "owner_pid": 99999999,
            }
            result = updater_apply.run_apply_job(
                job,
                start_server_fn=lambda j: spawned.append(j),
                is_alive_fn=lambda pid: False,
            )
            self.assertEqual(result["phase"], "completed")
            self.assertEqual(result["note"], "owner_exited_during_update")
            self.assertEqual(spawned, [])
            self.assertEqual(server_version.resolve_app_version(install_dir), "1.4.0")

    def test_manual_rollback_job_restores_local_backup(self):
        starter = _TrackingServerStarter()
        self.addCleanup(starter.cleanup)
        with tempfile.TemporaryDirectory() as tmp:
            install_dir = _create_mini_app(os.path.join(tmp, "obs-widgets"), "1.4.0")
            data_dir = os.path.join(tmp, "AppSupport", "OBS_Widgets", "data")
            os.makedirs(data_dir, exist_ok=True)
            dirs = updater.resolve_updater_dirs(install_dir, data_dir)

            # Create v1.3.1 backup
            backup_dir = os.path.join(dirs["backups_dir"], "v1.3.1_20261226T000000Z_abc")
            _create_mini_app(os.path.join(backup_dir, "app"), "1.3.1")
            with open(os.path.join(backup_dir, updater_apply.BACKUP_META_FILENAME), "w", encoding="utf-8") as fh:
                json.dump(
                    {
                        "from_version": "1.3.1",
                        "to_version": "1.4.0",
                        "created_epoch": 1000.0,
                        "backed_up_entries": ["server.py", "obs_widgets_launcher.lua", "server", server_version.PACKAGE_MARKER_FILENAME],
                    },
                    fh,
                )

            port = _find_free_port()
            job = {
                "mode": "rollback",
                "tx_id": "rb1",
                "from_version": "1.4.0",
                "to_version": "1.3.1",
                "install_dir": install_dir,
                "data_dir": data_dir,
                "updater_dir": dirs["updater_dir"],
                "backups_dir": dirs["backups_dir"],
                "backup_dir": backup_dir,
                "server_python_exe": sys.executable,
                "port": port,
                "old_server_pid": None,
                "owner_pid": os.getpid(),
                "health_timeout_sec": 8.0,
            }
            result = updater_apply.run_rollback_job(job, start_server_fn=starter)
            self.assertEqual(result["phase"], "rolled_back")
            self.assertEqual(server_version.resolve_app_version(install_dir), "1.3.1")
            self.assertTrue(os.path.isdir(backup_dir))

    def test_rollback_safety_backup_failure_restarts_and_records_state(self):
        # 監査Round1 medium (T4): create_backup失敗時に旧サーバー復帰・確定状態記録
        with tempfile.TemporaryDirectory() as tmp:
            install_dir = _create_mini_app(os.path.join(tmp, "obs-widgets"), "1.4.0")
            data_dir = os.path.join(tmp, "AppSupport", "OBS_Widgets", "data")
            os.makedirs(data_dir, exist_ok=True)
            dirs = updater.resolve_updater_dirs(install_dir, data_dir)
            backup_dir = os.path.join(dirs["backups_dir"], "v1.3.1_20261226T000000Z_abc")
            _create_mini_app(os.path.join(backup_dir, "app"), "1.3.1")
            job = {
                "mode": "rollback", "tx_id": "rb_fail", "from_version": "1.4.0", "to_version": "1.3.1",
                "install_dir": install_dir, "data_dir": data_dir, "updater_dir": dirs["updater_dir"],
                "backups_dir": dirs["backups_dir"], "backup_dir": backup_dir,
                "server_python_exe": sys.executable, "port": _find_free_port(),
                "old_server_pid": None, "owner_pid": os.getpid(), "health_timeout_sec": 1.0,
            }
            started = []
            with mock.patch.object(updater_apply, "create_backup", side_effect=OSError("disk full")):
                result = updater_apply.run_rollback_job(
                    job,
                    start_server_fn=lambda j: started.append(j) or object(),
                    health_check_fn=lambda *a, **k: (True, "ok"),
                    is_alive_fn=lambda pid: True,
                )
            self.assertEqual(result["phase"], "rolled_back")
            self.assertEqual(result["error_code"], "safety_backup_failed")
            self.assertEqual(len(started), 1)
            self.assertEqual(server_version.resolve_app_version(install_dir), "1.4.0")
            state = updater.read_updater_state(dirs["updater_dir"])
            self.assertEqual(state["phase"], "rolled_back")

    def test_lock_wait_timeout_leaves_install_dir_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            install_dir = _create_mini_app(os.path.join(tmp, "obs-widgets"), "1.3.1")
            data_dir = os.path.join(tmp, "AppSupport", "OBS_Widgets", "data")
            os.makedirs(data_dir, exist_ok=True)
            dirs = updater.resolve_updater_dirs(install_dir, data_dir)
            staging_dir = os.path.join(dirs["staging_dir"], "v1.4.0_tx_lock")
            staging_app_dir = _create_mini_app(os.path.join(staging_dir, "obs-widgets"), "1.4.0")

            job = {
                "mode": "apply",
                "tx_id": "tx_lock",
                "from_version": "1.3.1",
                "to_version": "1.4.0",
                "install_dir": install_dir,
                "data_dir": data_dir,
                "updater_dir": dirs["updater_dir"],
                "backups_dir": dirs["backups_dir"],
                "staging_dir": staging_dir,
                "staging_app_dir": staging_app_dir,
                "server_python_exe": sys.executable,
                "port": _find_free_port(),
                "old_server_pid": os.getpid(),
                "owner_pid": os.getpid(),
                "lock_wait_timeout_sec": 0.2,
            }
            result = updater_apply.run_apply_job(job, lock_wait_fn=lambda *a, **kw: False)
            self.assertEqual(result["phase"], "rolled_back")
            self.assertEqual(result["error_code"], "file_lock_timeout")
            self.assertEqual(server_version.resolve_app_version(install_dir), "1.3.1")

    def test_cleanup_stale_temp_runtimes_removes_only_old_dirs(self):
        with tempfile.TemporaryDirectory() as tmp:
            old_dir = os.path.join(tmp, "obs_widgets_updater_rt_old")
            fresh_dir = os.path.join(tmp, "obs_widgets_updater_rt_fresh")
            current_dir = os.path.join(tmp, "obs_widgets_updater_rt_current")
            other_dir = os.path.join(tmp, "unrelated_dir")
            for d in (old_dir, fresh_dir, current_dir, other_dir):
                os.makedirs(d, exist_ok=True)
            old_ts = 1000.0
            os.utime(old_dir, (old_ts, old_ts))
            os.utime(current_dir, (old_ts, old_ts))
            os.utime(other_dir, (old_ts, old_ts))

            removed = updater_apply._cleanup_stale_temp_runtimes(
                current_temp_dir=current_dir,
                temp_root=tmp,
                max_age_sec=3600.0,
            )
            self.assertEqual(removed, ["obs_widgets_updater_rt_old"])
            self.assertFalse(os.path.exists(old_dir))
            self.assertTrue(os.path.exists(fresh_dir))
            self.assertTrue(os.path.exists(current_dir))
            self.assertTrue(os.path.exists(other_dir))

    def test_validate_install_import_only_handles_isolated_sys_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            install_dir = _create_mini_app(os.path.join(tmp, "テスト 環境", "obs-widgets"), "1.4.0")
            real_run = subprocess.run

            def _isolated_run(cmd, **kwargs):
                # Simulate Windows Embeddable Python (._pth unedited): cwd is NOT in sys.path via -I
                isolated_cmd = [cmd[0], "-I", *cmd[1:]]
                return real_run(isolated_cmd, **kwargs)

            with mock.patch.object(updater_apply.subprocess, "run", side_effect=_isolated_run):
                ok, reason = updater_apply._validate_install_import_only(install_dir, sys.executable)
            self.assertTrue(ok, reason)
            self.assertEqual(reason, "ok")

    def test_start_server_process_omits_std_handles_on_windows(self):
        with tempfile.TemporaryDirectory() as tmp:
            install_dir = _create_mini_app(os.path.join(tmp, "obs-widgets"), "1.4.0")
            job = {
                "install_dir": install_dir,
                "data_dir": os.path.join(tmp, "data"),
                "port": 18080,
                "server_python_exe": "pythonw.exe",
                "requires_bundled_python": False,
            }
            captured: dict = {}

            def _fake_popen(cmd, **kwargs):
                captured["cmd"] = cmd
                captured["kwargs"] = kwargs
                return mock.Mock(pid=1234)

            with (
                mock.patch.object(updater_apply.os, "name", "nt"),
                mock.patch.object(updater_apply.subprocess, "Popen", side_effect=_fake_popen),
            ):
                updater_apply.start_server_process(job)

            self.assertNotIn("stdin", captured["kwargs"])
            self.assertNotIn("stdout", captured["kwargs"])
            self.assertNotIn("stderr", captured["kwargs"])
            self.assertIn("creationflags", captured["kwargs"])

    def test_manual_rollback_preserves_two_generations_and_removes_new_managed_dir(self):
        starter = _TrackingServerStarter()
        self.addCleanup(starter.cleanup)
        with tempfile.TemporaryDirectory() as tmp:
            install_dir = _create_mini_app(os.path.join(tmp, "obs-widgets"), "1.4.0")
            # Extra top-level managed directory added only in v1.4.0
            os.makedirs(os.path.join(install_dir, "WebCanvas"), exist_ok=True)
            with open(os.path.join(install_dir, "WebCanvas", "new.html"), "w", encoding="utf-8") as fh:
                fh.write("new in 1.4.0")
            # Unknown user file must survive rollback
            with open(os.path.join(install_dir, "keep_user.txt"), "w", encoding="utf-8") as fh:
                fh.write("stay")

            data_dir = os.path.join(tmp, "AppSupport", "OBS_Widgets", "data")
            os.makedirs(data_dir, exist_ok=True)
            dirs = updater.resolve_updater_dirs(install_dir, data_dir)

            # Pre-create 2 valid backups: v1.2.0 (older) and v1.3.0 (newer)
            for idx, ver in enumerate(("1.2.0", "1.3.0")):
                bdir = os.path.join(dirs["backups_dir"], f"v{ver}_20261226T00000{idx}Z")
                _create_mini_app(os.path.join(bdir, "app"), ver)
                with open(os.path.join(bdir, updater_apply.BACKUP_META_FILENAME), "w", encoding="utf-8") as fh:
                    json.dump(
                        {
                            "from_version": ver,
                            "to_version": "1.4.0",
                            "created_epoch": 1000.0 + idx,
                            "backed_up_entries": [
                                "server.py",
                                "obs_widgets_launcher.lua",
                                "server",
                                server_version.PACKAGE_MARKER_FILENAME,
                            ],
                        },
                        fh,
                    )

            target_backup = os.path.join(dirs["backups_dir"], "v1.3.0_20261226T000001Z")
            port = _find_free_port()
            job = {
                "mode": "rollback",
                "tx_id": "rb_keep2",
                "from_version": "1.4.0",
                "to_version": "1.3.0",
                "install_dir": install_dir,
                "data_dir": data_dir,
                "updater_dir": dirs["updater_dir"],
                "backups_dir": dirs["backups_dir"],
                "backup_dir": target_backup,
                "server_python_exe": sys.executable,
                "port": port,
                "old_server_pid": None,
                "owner_pid": os.getpid(),
                "health_timeout_sec": 8.0,
                "max_backup_generations": 2,
            }
            result = updater_apply.run_rollback_job(job, start_server_fn=starter)
            self.assertEqual(result["phase"], "rolled_back")
            self.assertEqual(server_version.resolve_app_version(install_dir), "1.3.0")
            # Newly added managed dir removed; user file preserved
            self.assertFalse(os.path.exists(os.path.join(install_dir, "WebCanvas")))
            self.assertTrue(os.path.isfile(os.path.join(install_dir, "keep_user.txt")))
            # Both v1.3.0 and v1.2.0 remain intact (safety_dir was NOT placed in backups_dir)
            remaining = [b["from_version"] for b in updater.list_valid_backups(dirs["backups_dir"])]
            self.assertEqual(remaining, ["1.3.0", "1.2.0"])
            safety_root = os.path.join(dirs["updater_dir"], "rollback_safety")
            self.assertEqual(os.listdir(safety_root) if os.path.isdir(safety_root) else [], [])


class _StubHandlerServer(ThreadingHTTPServer):
    def __init__(self, addr, cls):
        super().__init__(addr, cls)
        self.request_shutdown = lambda: True


class TestUpdaterApiAuthorization(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.token = "test-updater-token-123456"
        self.srv = _StubHandlerServer(("127.0.0.1", 0), server_handler.UnifiedWidgetHandler)
        self.port = self.srv.server_address[1]
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()
        self.orig_get_token = server_handler.get_or_create_api_token
        server_handler.get_or_create_api_token = lambda: self.token

    def tearDown(self):
        server_handler.get_or_create_api_token = self.orig_get_token
        self.srv.shutdown()
        self.srv.server_close()
        self.thread.join(timeout=3)
        self.tmp.cleanup()

    def _req(self, method: str, path: str, *, headers=None, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        resp = None
        try:
            hdrs = {"Host": f"127.0.0.1:{self.port}"}
            if headers:
                hdrs.update(headers)
            raw = None
            if body is not None:
                raw = json.dumps(body).encode("utf-8")
                hdrs.setdefault("Content-Type", "application/json")
                hdrs.setdefault("Content-Length", str(len(raw)))
            conn.putrequest(method, path)
            for k, v in hdrs.items():
                conn.putheader(k, v)
            conn.endheaders(raw)
            resp = conn.getresponse()
            try:
                raw_resp = resp.read()
                data = json.loads(raw_resp.decode("utf-8")) if raw_resp else {}
            except ConnectionResetError:
                data = {}
            conn_hdr = resp.getheader("Connection") or ""
            return resp.status, data, conn_hdr
        finally:
            if resp is not None:
                resp.close()
            conn.close()

    def test_triple_guard_rejects_null_cross_multivalue_lan_and_missing_token_with_zero_side_effects(self):
        apply_mock = mock.Mock(return_value={"status": "accepted"})
        rb_mock = mock.Mock(return_value={"status": "accepted"})
        same_origin = f"http://127.0.0.1:{self.port}"

        with (
            mock.patch.object(server_handler, "prepare_and_launch_update", apply_mock),
            mock.patch.object(server_handler, "prepare_and_launch_rollback", rb_mock),
            mock.patch.object(server_handler, "SELF_UPDATE_SUPPORTED", True),
        ):
            for path in ("/api/updater/apply", "/api/updater/rollback"):
                # 1. Origin: null (even with valid token) -> 403 + close
                st, _, ch = self._req("POST", path, headers={"Origin": "null", "X-Widget-Token": self.token}, body={})
                self.assertEqual(st, 403, path)
                self.assertEqual(ch.lower(), "close")

                # 2. Cross-origin (even with valid token) -> 403 + close
                st, _, ch = self._req("POST", path, headers={"Origin": "https://evil.example", "X-Widget-Token": self.token}, body={})
                self.assertEqual(st, 403, path)
                self.assertEqual(ch.lower(), "close")

                # 3. Multi-value Origin mixing same + evil (even with valid token) -> 403 + close
                st, _, ch = self._req(
                    "POST",
                    path,
                    headers={"Origin": f"{same_origin}, https://evil.example", "X-Widget-Token": self.token},
                    body={},
                )
                self.assertEqual(st, 403, path)
                self.assertEqual(ch.lower(), "close")

                # 4. Missing token on localhost -> 401 + close
                st, _, ch = self._req("POST", path, headers={"Origin": same_origin}, body={})
                self.assertEqual(st, 401, path)
                self.assertEqual(ch.lower(), "close")

                # 5. Wrong token on localhost -> 401 + close
                st, _, ch = self._req("POST", path, headers={"Origin": same_origin, "X-Widget-Token": "wrong"}, body={})
                self.assertEqual(st, 401, path)
                self.assertEqual(ch.lower(), "close")

                # 6. Non-local client (RFC 5737 TEST-NET) WITH valid token -> 403 + close
                with mock.patch.object(server_handler.UnifiedWidgetHandler, "_client_ip", return_value="198.51.100.10"):
                    st, _, ch = self._req("POST", path, headers={"Origin": same_origin, "X-Widget-Token": self.token}, body={})
                    self.assertEqual(st, 403, path)
                    self.assertEqual(ch.lower(), "close")

            # GET /api/updater/status rejects cross-origin & multi-value Origin
            st, _, ch = self._req("GET", "/api/updater/status", headers={"Origin": f"{same_origin}, https://evil.example"})
            self.assertEqual(st, 403)
            self.assertEqual(ch.lower(), "close")

            # Arbitrary download_url -> 400 + zero side effects
            st, data, _ = self._req(
                "POST",
                "/api/updater/apply",
                headers={"Origin": same_origin, "X-Widget-Token": self.token},
                body={"download_url": "https://evil.example/payload.zip"},
            )
            self.assertEqual(st, 400)
            self.assertEqual(data["code"], "arbitrary_url_forbidden")

            self.assertEqual(apply_mock.call_count, 0)
            self.assertEqual(rb_mock.call_count, 0)

    def test_dev_mode_disables_apply_and_rollback_with_zero_side_effects(self):
        apply_mock = mock.Mock()
        same_origin = f"http://127.0.0.1:{self.port}"
        with (
            mock.patch.object(server_handler, "prepare_and_launch_update", apply_mock),
            mock.patch.object(server_handler, "SELF_UPDATE_SUPPORTED", False),
            mock.patch.object(server_handler, "SELF_UPDATE_DISABLED_REASON", "dev_git_worktree"),
        ):
            for path in ("/api/updater/apply", "/api/updater/rollback"):
                st, data, ch = self._req(
                    "POST",
                    path,
                    headers={"Origin": same_origin, "X-Widget-Token": self.token},
                    body={},
                )
                self.assertEqual(st, 409)
                self.assertEqual(data["code"], "dev_git_worktree")
                self.assertEqual(ch.lower(), "close")
            self.assertEqual(apply_mock.call_count, 0)

    def test_tls_server_apply_passes_http_port_not_tls_port(self):
        apply_mock = mock.Mock(return_value={"status": "accepted", "phase": "applying"})
        same_tls_origin = f"https://127.0.0.1:{self.port}"
        with (
            mock.patch.object(server_handler, "prepare_and_launch_update", apply_mock),
            mock.patch.object(server_handler, "SELF_UPDATE_SUPPORTED", True),
            mock.patch.object(self.srv, "is_tls_server", True, create=True),
        ):
            st, _, _ = self._req(
                "POST",
                "/api/updater/apply",
                headers={"Origin": same_tls_origin, "X-Widget-Token": self.token},
                body={"target_version": "1.4.0"},
            )
            self.assertEqual(st, 202)
            self.assertEqual(apply_mock.call_count, 1)
            self.assertEqual(apply_mock.call_args.kwargs["port"], server_handler.PORT)


if __name__ == "__main__":
    unittest.main()

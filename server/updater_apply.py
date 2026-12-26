#!/usr/bin/env python3
"""自己アップデーター 外部デタッチ適用ヘルパー (Issue #231 Phase 2)。

設計不変条件:
- 完全スタンドアロン（Python 標準ライブラリのみ依存、`<install_dir>/server/*` を import しない）。
  これにより `%TEMP%/obs_widgets_updater_rt_<id>/` へ複製された状態で `<install_dir>` を
  排他ロックせずに退避・差し替え・再起動・ヘルスチェック・ロールバックできる。
- `data/`・`.git`・`extensions/` およびユーザーが `<install_dir>` へ置いた未知ファイル／フォルダは
  一切削除・上書きしない。
- ロールバック自体の失敗時は `<backup_dir>` と `<install_dir>` のどちらも削除せず、
  `state.json` に `phase="rollback_failed"` と手動復旧手順を記録する。
- 更新中に `owner_pid`（OBS）が終了した場合は置き換え・整合検証までやり切ったうえで
  孤児サーバーを残さず正常終了する。
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Sequence

PACKAGE_MARKER_FILENAME = ".obs-widgets-package.json"
STATE_FILENAME = "state.json"
LOCK_FILENAME = "update.lock"
BACKUP_META_FILENAME = "backup_meta.json"
DISK_SPACE_MARGIN_BYTES = 100 * 1024 * 1024
DEFAULT_MAX_BACKUP_GENERATIONS = 2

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
        PACKAGE_MARKER_FILENAME,
        "pngtuber_config.example.json",
        "twitch_config.example.json",
        "voice_command_config.example.json",
    }
)

CONFIG_SNAPSHOT_FILES = (
    "twitch_config.json",
    "stream_prep.json",
    "pngtuber_config.json",
    "voice_command_config.json",
    "comment_viewer_users.json",
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _timestamp_slug() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _norm_abs(path: str | os.PathLike[str]) -> str:
    return os.path.normpath(os.path.abspath(os.fspath(path)))


def _is_within_dir(candidate: str, parent: str) -> bool:
    try:
        c_real = os.path.normcase(os.path.realpath(candidate))
        p_real = os.path.normcase(os.path.realpath(parent))
        return os.path.commonpath([c_real, p_real]) == p_real
    except (OSError, ValueError):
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


def _write_state(updater_dir: str, state: dict[str, Any]) -> None:
    payload = dict(state)
    payload["updated_at"] = _utc_now_iso()
    _atomic_write_json(os.path.join(_norm_abs(updater_dir), STATE_FILENAME), payload, mode=0o600)


def _update_lock_owner(updater_dir: str, *, pid: int, to_version: str = "") -> None:
    lock_path = os.path.join(_norm_abs(updater_dir), LOCK_FILENAME)
    payload = {
        "pid": int(pid),
        "role": "helper",
        "to_version": to_version,
        "acquired_at": _utc_now_iso(),
    }
    _atomic_write_json(lock_path, payload, mode=0o600)


def _release_lock(updater_dir: str, *, expected_pid: int | None = None) -> None:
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


def _is_process_alive(pid: object) -> bool:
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


def _compute_dir_size(path: str) -> int:
    if not path or not os.path.isdir(path) or os.path.islink(path):
        return 0
    total = 0
    for root, dirnames, filenames in os.walk(path, followlinks=False):
        dirnames[:] = [d for d in dirnames if not os.path.islink(os.path.join(root, d))]
        for name in filenames:
            full = os.path.join(root, name)
            try:
                if not os.path.islink(full):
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


def _check_disk_space_for_backup(install_dir: str, backups_dir: str) -> None:
    required = _compute_dir_size(install_dir) + DISK_SPACE_MARGIN_BYTES
    checked_devs: set[int] = set()
    for path in (backups_dir, install_dir):
        anc = _existing_ancestor(path)
        try:
            dev = os.stat(anc).st_dev
        except OSError:
            dev = None
        if dev is not None and dev in checked_devs:
            continue
        if dev is not None:
            checked_devs.add(dev)
        usage = shutil.disk_usage(anc)
        if int(usage.free) < required:
            need_mb = max(1, (required + 1024 * 1024 - 1) // (1024 * 1024))
            free_mb = max(0, int(usage.free) // (1024 * 1024))
            raise OSError(f"insufficient disk space for backup (need ~{need_mb}MB, free ~{free_mb}MB)")


def _copy_entry_atomic(src: str, dst: str) -> None:
    if os.path.islink(src):
        return
    if os.path.isdir(src):
        if os.path.lexists(dst):
            _remove_tree_safe(dst)
        shutil.copytree(src, dst, symlinks=False)
    elif os.path.isfile(src):
        parent = os.path.dirname(os.path.abspath(dst))
        os.makedirs(parent, exist_ok=True)
        fd, tmp_dst = tempfile.mkstemp(prefix=".apply.tmp.", dir=parent)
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


def _check_python_file_unlocked(pythonw_path: str) -> bool:
    if not os.path.isfile(pythonw_path):
        return True
    if os.name != "nt":
        return True
    probe = pythonw_path + ".lockprobe"
    try:
        os.replace(pythonw_path, probe)
        os.replace(probe, pythonw_path)
        return True
    except OSError:
        if os.path.exists(probe) and not os.path.exists(pythonw_path):
            try:
                os.replace(probe, pythonw_path)
            except OSError:
                pass
        return False


def wait_for_old_server_and_locks(
    old_server_pid: int | None,
    install_dir: str,
    *,
    timeout_sec: float = 15.0,
    poll_interval: float = 0.2,
    is_alive_fn: Callable[[object], bool] = _is_process_alive,
) -> bool:
    """旧サーバー PID の終了および Windows `pythonw.exe` ロック解除を最大 `timeout_sec` 秒待つ。"""
    deadline = time.monotonic() + max(0.5, float(timeout_sec))
    pythonw_path = os.path.join(install_dir, "python", "pythonw.exe")
    while time.monotonic() < deadline:
        if old_server_pid and is_alive_fn(old_server_pid):
            time.sleep(poll_interval)
            continue
        if _check_python_file_unlocked(pythonw_path):
            return True
        time.sleep(poll_interval)
    return (not old_server_pid or not is_alive_fn(old_server_pid)) and _check_python_file_unlocked(pythonw_path)


def _detect_launcher_changed(install_dir: str, staging_app_dir: str) -> bool:
    old_lua = os.path.join(install_dir, "obs_widgets_launcher.lua")
    new_lua = os.path.join(staging_app_dir, "obs_widgets_launcher.lua")
    if not os.path.isfile(new_lua):
        return False
    if not os.path.isfile(old_lua):
        return True
    try:
        with open(old_lua, "rb") as fh1, open(new_lua, "rb") as fh2:
            return fh1.read() != fh2.read()
    except OSError:
        return True


def create_backup(
    install_dir: str,
    data_dir: str,
    backups_dir: str,
    *,
    from_version: str,
    to_version: str,
    managed_entries: frozenset[str],
    launcher_changed: bool = False,
) -> tuple[str, list[str]]:
    """管理対象アプリ構成と主要設定 JSON の軽量スナップショットを `backups_dir` へ作成する。"""
    _check_disk_space_for_backup(install_dir, backups_dir)
    os.makedirs(backups_dir, exist_ok=True)
    backup_name = f"v{from_version}_{_timestamp_slug()}_{secrets.token_hex(3)}"
    backup_dir = _norm_abs(os.path.join(backups_dir, backup_name))
    app_backup_dir = os.path.join(backup_dir, "app")
    cfg_snapshot_dir = os.path.join(backup_dir, "config_snapshot")
    os.makedirs(app_backup_dir, exist_ok=True)

    backed_up_entries: list[str] = []
    try:
        for name in sorted(os.listdir(install_dir)):
            if name in PROTECTED_NEVER_TOUCH_ENTRIES:
                continue
            if name not in managed_entries:
                continue
            src = os.path.join(install_dir, name)
            if os.path.islink(src):
                continue
            dst = os.path.join(app_backup_dir, name)
            _copy_entry_atomic(src, dst)
            backed_up_entries.append(name)

        snapshot_count = 0
        if data_dir and os.path.isdir(data_dir):
            os.makedirs(cfg_snapshot_dir, mode=0o700, exist_ok=True)
            for fname in CONFIG_SNAPSHOT_FILES:
                src_cfg = os.path.join(data_dir, fname)
                if os.path.islink(src_cfg) or not os.path.isfile(src_cfg):
                    continue
                dst_cfg = os.path.join(cfg_snapshot_dir, fname)
                shutil.copy2(src_cfg, dst_cfg)
                try:
                    os.chmod(dst_cfg, 0o600)
                except OSError:
                    pass
                snapshot_count += 1

        meta = {
            "backup_id": backup_name,
            "from_version": from_version,
            "to_version": to_version,
            "created_at": _utc_now_iso(),
            "created_epoch": time.time(),
            "launcher_changed": bool(launcher_changed),
            "backed_up_entries": backed_up_entries,
            "config_snapshot_count": snapshot_count,
        }
        _atomic_write_json(os.path.join(backup_dir, BACKUP_META_FILENAME), meta, mode=0o600)
        return backup_dir, backed_up_entries
    except Exception:
        try:
            _remove_tree_safe(backup_dir)
        except OSError:
            pass
        raise


def apply_staged_files(
    install_dir: str,
    staging_app_dir: str,
    *,
    backed_up_entries: Sequence[str],
    staged_entries: Sequence[str],
) -> None:
    """ステージング済み新版ファイルを `<install_dir>` へ配置する（未知ファイル・data/・.git 保護）。"""
    backed_set = set(backed_up_entries)
    staged_set = set(staged_entries)

    # 先に新版ファイルを原子置換／コピー
    for name in sorted(staged_set):
        if name in PROTECTED_NEVER_TOUCH_ENTRIES:
            continue
        if "/" in name or "\\" in name or name in ("", ".", ".."):
            continue
        src = os.path.join(staging_app_dir, name)
        if os.path.islink(src) or not os.path.lexists(src):
            continue
        dst = os.path.join(install_dir, name)
        _copy_entry_atomic(src, dst)

    # 旧版にのみ存在した管理対象エントリを除去
    for name in sorted(backed_set - staged_set):
        if name in PROTECTED_NEVER_TOUCH_ENTRIES:
            continue
        if "/" in name or "\\" in name or name in ("", ".", ".."):
            continue
        target = os.path.join(install_dir, name)
        if os.path.lexists(target):
            _remove_tree_safe(target)


def restore_from_backup(
    install_dir: str,
    backup_dir: str,
    *,
    staged_entries: Sequence[str] = (),
) -> list[str]:
    """`<backup_dir>/app/` から `<install_dir>` を復元する（未知ファイル・data/・.git 保護）。"""
    app_backup = os.path.join(_norm_abs(backup_dir), "app")
    meta_path = os.path.join(_norm_abs(backup_dir), BACKUP_META_FILENAME)
    if not os.path.isdir(app_backup) or not os.path.isfile(meta_path):
        raise FileNotFoundError(f"backup is missing or incomplete: {backup_dir}")
    with open(meta_path, "r", encoding="utf-8") as fh:
        meta = json.load(fh)
    backed_up = set(meta.get("backed_up_entries") or [])
    if not backed_up:
        backed_up = set(os.listdir(app_backup))

    # 新版でのみ追加された管理対象エントリを除去
    for name in staged_entries:
        if name in PROTECTED_NEVER_TOUCH_ENTRIES or name in backed_up:
            continue
        if "/" in name or "\\" in name or name in ("", ".", ".."):
            continue
        target = os.path.join(install_dir, name)
        if os.path.lexists(target):
            _remove_tree_safe(target)

    restored: list[str] = []
    for name in sorted(os.listdir(app_backup)):
        if name in PROTECTED_NEVER_TOUCH_ENTRIES:
            continue
        if "/" in name or "\\" in name or name in ("", ".", ".."):
            continue
        src = os.path.join(app_backup, name)
        if os.path.islink(src):
            continue
        dst = os.path.join(install_dir, name)
        _copy_entry_atomic(src, dst)
        restored.append(name)
    return restored


def _build_server_env(job: dict[str, Any]) -> dict[str, str]:
    env = os.environ.copy()
    env["OBS_WIDGETS_PORT"] = str(int(job["port"]))
    if job.get("data_dir"):
        env["OBS_WIDGETS_DATA_DIR"] = str(job["data_dir"])
    owner_pid = job.get("owner_pid")
    if isinstance(owner_pid, int) and not isinstance(owner_pid, bool) and owner_pid > 0:
        env["OBS_WIDGETS_OWNER_PID"] = str(owner_pid)
    else:
        env.pop("OBS_WIDGETS_OWNER_PID", None)
    for k, v in (job.get("env_passthrough") or {}).items():
        if k == "OBS_WIDGETS_DATA_DIR" and job.get("data_dir"):
            continue
        env[str(k)] = str(v)
    return env


def start_server_process(job: dict[str, Any]) -> subprocess.Popen[Any]:
    """`<install_dir>/server.py` を元の `OBS_WIDGETS_PORT` / `OBS_WIDGETS_OWNER_PID` でデタッチ起動する。"""
    install_dir = _norm_abs(job["install_dir"])
    server_py = os.path.join(install_dir, "server.py")
    data_dir = str(job.get("data_dir") or "")
    python_exe = str(job.get("server_python_exe") or sys.executable)
    bundled_py = os.path.join(install_dir, "python", "pythonw.exe")
    if os.name == "nt" and job.get("requires_bundled_python") and os.path.isfile(bundled_py):
        python_exe = bundled_py

    env = _build_server_env(job)
    kwargs: dict[str, Any] = {
        "cwd": install_dir,
        "env": env,
        "close_fds": True,
    }
    log_fh = None
    if os.name == "nt":
        # Windows pythonw.exe では stdin/stdout/stderr を 1 つでも指定すると
        # STARTF_USESTDHANDLES が立ち、server.py の _redirect_stdio_if_needed() が
        # sys.stdout/sys.stderr is None 判定をスキップして server.log が無記録になるため省略する。
        detached_flag = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
        new_group_flag = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        no_window_flag = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        kwargs["creationflags"] = detached_flag | new_group_flag | no_window_flag
    else:
        kwargs["stdin"] = subprocess.DEVNULL
        kwargs["start_new_session"] = True
        if data_dir:
            logs_dir = os.path.join(data_dir, "logs")
            os.makedirs(logs_dir, exist_ok=True)
            log_fh = open(os.path.join(logs_dir, "server.log"), "ab")
            kwargs["stdout"] = log_fh
            kwargs["stderr"] = log_fh
        else:
            kwargs["stdout"] = subprocess.DEVNULL
            kwargs["stderr"] = subprocess.DEVNULL
    try:
        return subprocess.Popen([python_exe, server_py], **kwargs)
    finally:
        if log_fh is not None:
            try:
                log_fh.close()
            except OSError:
                pass


def stop_server_process(proc: Any, *, timeout_sec: float = 5.0) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is not None:
            return
        proc.terminate()
        proc.wait(timeout=timeout_sec)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
            proc.wait(timeout=3.0)
        except Exception:
            pass
    except Exception:
        pass


def poll_server_health(
    port: int,
    expected_version: str,
    *,
    proc: Any = None,
    timeout_sec: float = 20.0,
    poll_interval: float = 0.3,
) -> tuple[bool, str]:
    """`http://127.0.0.1:<port>/api/config` で `status=='ok'` かつ `app_version==expected_version` を確認する。"""
    url = f"http://127.0.0.1:{int(port)}/api/config"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + max(1.0, float(timeout_sec))
    last_reason = "no_response"
    while time.monotonic() < deadline:
        if proc is not None and proc.poll() is not None:
            return False, f"server_exited_early (code={proc.returncode})"
        try:
            req = urllib.request.Request(url, method="GET")
            with opener.open(req, timeout=2.0) as resp:
                if resp.status == 200:
                    body = json.loads(resp.read(256 * 1024).decode("utf-8"))
                    if isinstance(body, dict) and body.get("status") == "ok":
                        got_ver = str(body.get("app_version") or "")
                        if got_ver == expected_version:
                            return True, "ok"
                        last_reason = f"version_mismatch (expected={expected_version}, got={got_ver})"
                    else:
                        last_reason = "invalid_config_status"
                else:
                    last_reason = f"http_{resp.status}"
        except (urllib.error.URLError, TimeoutError, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            last_reason = type(exc).__name__
        time.sleep(poll_interval)
    return False, f"health_check_timeout ({last_reason})"


def _prune_backups_standalone(
    backups_dir: str,
    *,
    max_generations: int = DEFAULT_MAX_BACKUP_GENERATIONS,
    protected_dirs: Sequence[str] = (),
) -> list[str]:
    if not os.path.isdir(backups_dir):
        return []
    protected_real = {os.path.normcase(os.path.realpath(p)) for p in protected_dirs if p}
    items: list[tuple[float, str, str]] = []
    for entry in os.scandir(backups_dir):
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
            sort_ts = float(meta.get("created_epoch") or os.path.getmtime(meta_path))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError):
            continue
        items.append((sort_ts, entry.name, _norm_abs(entry.path)))
    items.sort(key=lambda x: (x[0], x[1]), reverse=True)

    removed: list[str] = []
    kept = 0
    for _, name, bpath in items:
        if kept < max(0, int(max_generations)):
            kept += 1
            continue
        if os.path.normcase(os.path.realpath(bpath)) in protected_real:
            continue
        try:
            _remove_tree_safe(bpath)
            removed.append(name)
        except OSError:
            pass
    return removed


def _validate_install_import_only(install_dir: str, python_exe: str) -> tuple[bool, str]:
    """OBS 終了済み時（サーバー常駐させない場合）の最小 import 整合確認。

    Windows Embeddable Python (._pth 未編集) では `-c` 実行時に cwd が sys.path に入らないため、
    引数経由で install_dir を先頭へ明示挿入してから import を確認する。
    """
    try:
        proc = subprocess.run(
            [
                python_exe,
                "-c",
                "import sys; sys.path.insert(0, sys.argv[1]); import server.version, server.config",
                install_dir,
            ],
            cwd=install_dir,
            capture_output=True,
            text=True,
            timeout=10,
        )
        if proc.returncode == 0:
            return True, "ok"
        return False, f"import_check_failed (code={proc.returncode})"
    except Exception as exc:
        return False, f"import_check_error ({type(exc).__name__})"


def _cleanup_stale_temp_runtimes(
    current_temp_dir: str = "",
    *,
    temp_root: str | None = None,
    max_age_sec: float = 3600.0,
) -> list[str]:
    """過去のヘルパー実行で残った古い一時ランタイム複製ディレクトリを掃除する。"""
    root = tempfile.gettempdir() if temp_root is None else temp_root
    if not root or not os.path.isdir(root):
        return []
    current_real = os.path.normcase(os.path.realpath(current_temp_dir)) if current_temp_dir else ""
    now_ts = time.time()
    removed: list[str] = []
    try:
        entries = list(os.scandir(root))
    except OSError:
        return []
    for entry in entries:
        if not entry.name.startswith("obs_widgets_updater_rt_"):
            continue
        try:
            if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                continue
            entry_real = os.path.normcase(os.path.realpath(entry.path))
            if current_real and entry_real == current_real:
                continue
            age = now_ts - entry.stat(follow_symlinks=False).st_mtime
            if age < max_age_sec:
                continue
            _remove_tree_safe(entry.path)
            removed.append(entry.name)
        except OSError:
            continue
    return removed


def _cleanup_staging_and_temp(staging_dir: str, temp_runtime_dir: str, job_file_path: str = "") -> None:
    if staging_dir:
        try:
            _remove_tree_safe(staging_dir)
        except OSError:
            pass
    if job_file_path:
        try:
            if os.path.lexists(job_file_path):
                os.unlink(job_file_path)
        except OSError:
            pass
    if temp_runtime_dir:
        try:
            # 自分自身が temp_runtime_dir で実行中の場合、Windows では一部ファイルが残っても無視する
            _remove_tree_safe(temp_runtime_dir)
        except OSError:
            pass
    _cleanup_stale_temp_runtimes(temp_runtime_dir)


def _should_restart_server(owner_pid: object, is_alive_fn: Callable[[object], bool]) -> bool:
    if owner_pid is None:
        return True
    if not isinstance(owner_pid, int) or isinstance(owner_pid, bool) or owner_pid <= 0:
        return True
    return is_alive_fn(owner_pid)


def run_apply_job(
    job: dict[str, Any],
    *,
    job_file_path: str = "",
    apply_fn: Callable[..., None] = apply_staged_files,
    restore_fn: Callable[..., list[str]] = restore_from_backup,
    start_server_fn: Callable[[dict[str, Any]], Any] = start_server_process,
    stop_server_fn: Callable[[Any], None] = stop_server_process,
    health_check_fn: Callable[..., tuple[bool, str]] = poll_server_health,
    is_alive_fn: Callable[[object], bool] = _is_process_alive,
    lock_wait_fn: Callable[..., bool] = wait_for_old_server_and_locks,
    validate_import_fn: Callable[[str, str], tuple[bool, str]] = _validate_install_import_only,
) -> dict[str, Any]:
    """外部デタッチ適用ジョブを実行し、最終 `state.json` 辞書を返す。"""
    install_dir = _norm_abs(job["install_dir"])
    data_dir = str(job.get("data_dir") or "")
    updater_dir = _norm_abs(job["updater_dir"])
    backups_dir = _norm_abs(job["backups_dir"])
    staging_dir = str(job.get("staging_dir") or "")
    staging_app_dir = _norm_abs(job["staging_app_dir"])
    temp_runtime_dir = str(job.get("temp_runtime_dir") or "")
    from_version = str(job["from_version"])
    to_version = str(job["to_version"])
    port = int(job["port"])
    old_server_pid = job.get("old_server_pid")
    owner_pid = job.get("owner_pid")
    max_gens = int(job.get("max_backup_generations") or DEFAULT_MAX_BACKUP_GENERATIONS)
    lock_wait_timeout = float(job.get("lock_wait_timeout_sec") or 15.0)
    health_timeout = float(job.get("health_timeout_sec") or 20.0)
    tx_id = str(job.get("tx_id") or "")

    helper_pid = os.getpid()
    _update_lock_owner(updater_dir, pid=helper_pid, to_version=to_version)

    base_state: dict[str, Any] = {
        "tx_id": tx_id,
        "from_version": from_version,
        "to_version": to_version,
        "install_dir": install_dir,
        "staging_dir": staging_dir,
        "backup_dir": "",
        "port": port,
        "owner_pid": owner_pid,
        "helper_pid": helper_pid,
        "started_at": _utc_now_iso(),
    }

    backup_dir = ""
    backed_up_entries: list[str] = []
    staged_entries: list[str] = []
    launcher_changed = False

    try:
        # 1. 旧サーバー停止・ロック解除待ち
        _write_state(
            updater_dir,
            {
                **base_state,
                "phase": "applying",
                "subphase": "waiting_lock",
                "message": "旧サーバーの終了とファイルロック解除を待っています...",
            },
        )
        unlocked = lock_wait_fn(
            old_server_pid,
            install_dir,
            timeout_sec=lock_wait_timeout,
            is_alive_fn=is_alive_fn,
        )
        if not unlocked:
            final_state = {
                **base_state,
                "phase": "rolled_back",
                "subphase": "done",
                "error_code": "file_lock_timeout",
                "error_message": "旧サーバーまたは同梱 Python のロックが解除されなかったため、更新を中止しました（現行版は無傷です）。",
                "failed_at": _utc_now_iso(),
            }
            if (not old_server_pid or not is_alive_fn(old_server_pid)) and _should_restart_server(owner_pid, is_alive_fn):
                old_proc = start_server_fn(job)
                ok_old, _ = health_check_fn(port, from_version, proc=old_proc, timeout_sec=health_timeout)
                if not ok_old:
                    final_state["phase"] = "rollback_failed"
                    final_state["rollback_error"] = "old_server_restart_failed"
                    final_state["recovery_instructions"] = (
                        f"OBS を一度終了して再起動し、{install_dir} のサーバーが起動することを確認してください。"
                    )
            _write_state(updater_dir, final_state)
            _cleanup_staging_and_temp(staging_dir, temp_runtime_dir, job_file_path)
            return final_state

        # 2. バックアップ作成（置換の必須前提）
        staged_entries = sorted(
            name
            for name in os.listdir(staging_app_dir)
            if name not in PROTECTED_NEVER_TOUCH_ENTRIES
        )
        managed_entries = (KNOWN_MANAGED_TOP_ENTRIES | set(staged_entries)) - PROTECTED_NEVER_TOUCH_ENTRIES
        launcher_changed = _detect_launcher_changed(install_dir, staging_app_dir)

        _write_state(
            updater_dir,
            {
                **base_state,
                "phase": "applying",
                "subphase": "backing_up",
                "launcher_changed": launcher_changed,
                "staged_entries": staged_entries,
                "message": "現行版のバックアップを作成しています...",
            },
        )
        try:
            backup_dir, backed_up_entries = create_backup(
                install_dir,
                data_dir,
                backups_dir,
                from_version=from_version,
                to_version=to_version,
                managed_entries=managed_entries,
                launcher_changed=launcher_changed,
            )
        except Exception as exc:
            # 置換着手前のため <install_dir> は無傷。旧サーバーを復帰する
            final_state = {
                **base_state,
                "phase": "rolled_back",
                "subphase": "done",
                "error_code": "backup_failed",
                "error_message": f"バックアップ作成に失敗したため更新を中止しました（現行版は無傷です）: {type(exc).__name__}",
                "failed_at": _utc_now_iso(),
            }
            if _should_restart_server(owner_pid, is_alive_fn):
                old_proc = start_server_fn(job)
                ok_old, _ = health_check_fn(port, from_version, proc=old_proc, timeout_sec=health_timeout)
                if not ok_old:
                    final_state["phase"] = "rollback_failed"
                    final_state["rollback_error"] = "old_server_restart_failed"
                    final_state["recovery_instructions"] = (
                        f"OBS を一度終了して再起動し、{install_dir} のサーバーが起動することを確認してください。"
                    )
            _write_state(updater_dir, final_state)
            _cleanup_staging_and_temp(staging_dir, temp_runtime_dir, job_file_path)
            return final_state

        base_state["backup_dir"] = backup_dir
        base_state["launcher_changed"] = launcher_changed
        base_state["staged_entries"] = staged_entries

        # 3. 置き換え実行
        _write_state(
            updater_dir,
            {
                **base_state,
                "phase": "applying",
                "subphase": "replacing",
                "message": f"v{to_version} のファイルへ置き換えています...",
            },
        )
        new_proc = None
        failure_code = ""
        failure_message = ""
        try:
            apply_fn(
                install_dir,
                staging_app_dir,
                backed_up_entries=backed_up_entries,
                staged_entries=staged_entries,
            )
        except Exception as exc:
            failure_code = "replace_failed"
            failure_message = f"ファイルの置き換え中にエラーが発生したため自動ロールバックします: {type(exc).__name__}"

        # 4. 新版起動・ヘルスチェック（OBS が更新中に終了した場合は孤児サーバーを起動しない）
        if not failure_code:
            _write_state(
                updater_dir,
                {
                    **base_state,
                    "phase": "applying",
                    "subphase": "health_check",
                    "message": f"v{to_version} のサーバーを起動して動作確認しています...",
                },
            )
            if not _should_restart_server(owner_pid, is_alive_fn):
                python_exe = str(job.get("server_python_exe") or sys.executable)
                bundled_py = os.path.join(install_dir, "python", "pythonw.exe")
                if os.name == "nt" and job.get("requires_bundled_python") and os.path.isfile(bundled_py):
                    python_exe = bundled_py
                ok_imp, imp_reason = validate_import_fn(install_dir, python_exe)
                if ok_imp:
                    final_state = {
                        **base_state,
                        "phase": "completed",
                        "subphase": "done",
                        "completed_at": _utc_now_iso(),
                        "launcher_changed": launcher_changed,
                        "endroll_recopy_notice": True,
                        "note": "owner_exited_during_update",
                        "message": f"v{to_version} への更新が完了しました（更新中に OBS が終了したためサーバー起動はスキップしました）。",
                    }
                    _write_state(updater_dir, final_state)
                    _prune_backups_standalone(backups_dir, max_generations=max_gens)
                    _cleanup_staging_and_temp(staging_dir, temp_runtime_dir, job_file_path)
                    return final_state
                failure_code = "post_update_validation_failed"
                failure_message = f"更新後の整合確認に失敗したため自動ロールバックします: {imp_reason}"
            else:
                try:
                    new_proc = start_server_fn(job)
                    ok_new, reason_new = health_check_fn(
                        port,
                        to_version,
                        proc=new_proc,
                        timeout_sec=health_timeout,
                    )
                    if not ok_new:
                        failure_code = "health_check_failed"
                        failure_message = (
                            f"新版サーバー（v{to_version}）の動作確認に失敗したため"
                            f" v{from_version} へ自動ロールバックしました: {reason_new}"
                        )
                except Exception as exc:
                    failure_code = "new_server_start_failed"
                    failure_message = (
                        f"新版サーバー（v{to_version}）の起動に失敗したため"
                        f" v{from_version} へ自動ロールバックしました: {type(exc).__name__}"
                    )

        if not failure_code:
            final_state = {
                **base_state,
                "phase": "completed",
                "subphase": "done",
                "completed_at": _utc_now_iso(),
                "launcher_changed": launcher_changed,
                "endroll_recopy_notice": True,
                "message": f"v{to_version} への更新が完了しました。",
            }
            _write_state(updater_dir, final_state)
            _prune_backups_standalone(backups_dir, max_generations=max_gens)
            _cleanup_staging_and_temp(staging_dir, temp_runtime_dir, job_file_path)
            return final_state

        # 5. 自動ロールバック（失敗時はバックアップも現行領域も削除しない）
        stop_server_fn(new_proc)
        _write_state(
            updater_dir,
            {
                **base_state,
                "phase": "applying",
                "subphase": "rolling_back",
                "error_code": failure_code,
                "error_message": failure_message,
                "message": f"v{from_version} へ自動ロールバックしています...",
            },
        )
        try:
            restore_fn(install_dir, backup_dir, staged_entries=staged_entries)
            if _should_restart_server(owner_pid, is_alive_fn):
                old_proc = start_server_fn(job)
                ok_old, reason_old = health_check_fn(
                    port,
                    from_version,
                    proc=old_proc,
                    timeout_sec=health_timeout,
                )
                if not ok_old:
                    raise RuntimeError(f"old_server_health_check_failed: {reason_old}")
        except Exception as rb_exc:
            final_state = {
                **base_state,
                "phase": "rollback_failed",
                "subphase": "failed",
                "error_code": failure_code,
                "error_message": failure_message,
                "rollback_error": f"{type(rb_exc).__name__}: {rb_exc}",
                "backup_dir": backup_dir,
                "recovery_instructions": (
                    f"バックアップフォルダ（{backup_dir}/app）および現行フォルダ（{install_dir}）は"
                    "削除せずそのまま保持しています。OBS Studio を終了し、"
                    f"{backup_dir}/app の中身を {install_dir} へ上書きコピーしてから OBS を再起動してください。"
                ),
                "failed_at": _utc_now_iso(),
            }
            _write_state(updater_dir, final_state)
            _cleanup_staging_and_temp(staging_dir, temp_runtime_dir, job_file_path)
            return final_state

        final_state = {
            **base_state,
            "phase": "rolled_back",
            "subphase": "done",
            "error_code": failure_code,
            "error_message": failure_message,
            "backup_dir": backup_dir,
            "rolled_back_at": _utc_now_iso(),
            "message": failure_message,
        }
        _write_state(updater_dir, final_state)
        _cleanup_staging_and_temp(staging_dir, temp_runtime_dir, job_file_path)
        return final_state
    finally:
        _release_lock(updater_dir, expected_pid=helper_pid)


def run_rollback_job(
    job: dict[str, Any],
    *,
    job_file_path: str = "",
    restore_fn: Callable[..., list[str]] = restore_from_backup,
    start_server_fn: Callable[[dict[str, Any]], Any] = start_server_process,
    stop_server_fn: Callable[[Any], None] = stop_server_process,
    health_check_fn: Callable[..., tuple[bool, str]] = poll_server_health,
    is_alive_fn: Callable[[object], bool] = _is_process_alive,
    lock_wait_fn: Callable[..., bool] = wait_for_old_server_and_locks,
) -> dict[str, Any]:
    """ローカルバックアップからの手動ロールバックジョブを実行する。"""
    install_dir = _norm_abs(job["install_dir"])
    data_dir = str(job.get("data_dir") or "")
    updater_dir = _norm_abs(job["updater_dir"])
    backups_dir = _norm_abs(job["backups_dir"])
    backup_dir = _norm_abs(job["backup_dir"])
    temp_runtime_dir = str(job.get("temp_runtime_dir") or "")
    from_version = str(job["from_version"])
    target_version = str(job["to_version"])
    port = int(job["port"])
    old_server_pid = job.get("old_server_pid")
    owner_pid = job.get("owner_pid")
    lock_wait_timeout = float(job.get("lock_wait_timeout_sec") or 15.0)
    health_timeout = float(job.get("health_timeout_sec") or 20.0)
    tx_id = str(job.get("tx_id") or "")

    helper_pid = os.getpid()
    _update_lock_owner(updater_dir, pid=helper_pid, to_version=target_version)

    base_state: dict[str, Any] = {
        "tx_id": tx_id,
        "from_version": from_version,
        "to_version": target_version,
        "install_dir": install_dir,
        "backup_dir": backup_dir,
        "port": port,
        "owner_pid": owner_pid,
        "helper_pid": helper_pid,
        "started_at": _utc_now_iso(),
    }

    safety_dir = ""
    try:
        unlocked = lock_wait_fn(
            old_server_pid,
            install_dir,
            timeout_sec=lock_wait_timeout,
            is_alive_fn=is_alive_fn,
        )
        if not unlocked:
            final_state = {
                **base_state,
                "phase": "rollback_failed",
                "subphase": "failed",
                "error_code": "file_lock_timeout",
                "error_message": "旧サーバーのロックが解除されなかったためロールバックを中止しました。",
                "backup_dir": backup_dir,
                "recovery_instructions": f"OBS を終了後に {backup_dir}/app の内容を {install_dir} へ手動コピーしてください。",
            }
            _write_state(updater_dir, final_state)
            _cleanup_staging_and_temp("", temp_runtime_dir, job_file_path)
            return final_state

        # 手動ロールバック失敗時に現行版へ戻せるよう、本番 backups_dir とは別の一時退避領域へ退避する
        safety_root = os.path.join(updater_dir, "rollback_safety")
        current_managed_entries = sorted(
            name
            for name in os.listdir(install_dir)
            if name in KNOWN_MANAGED_TOP_ENTRIES and name not in PROTECTED_NEVER_TOUCH_ENTRIES
        )
        try:
            safety_dir, _ = create_backup(
                install_dir,
                data_dir,
                safety_root,
                from_version=from_version,
                to_version=target_version,
                managed_entries=frozenset(current_managed_entries),
            )
        except Exception as exc:
            # 退避失敗時は現行版未変更のため旧サーバーを再起動し確定結果を記録する (T4)
            restart_ok = True
            if _should_restart_server(owner_pid, is_alive_fn):
                try:
                    orig_proc = start_server_fn(job)
                    restart_ok, _ = health_check_fn(port, from_version, proc=orig_proc, timeout_sec=health_timeout)
                except Exception:
                    restart_ok = False
            final_state = {
                **base_state,
                "phase": "rolled_back" if restart_ok else "rollback_failed",
                "subphase": "done" if restart_ok else "failed",
                "error_code": "safety_backup_failed",
                "error_message": f"退避バックアップ作成に失敗したためロールバックを中止し現行版（v{from_version}）を維持しました: {type(exc).__name__}",
                "backup_dir": backup_dir,
            }
            if not restart_ok:
                final_state["recovery_instructions"] = f"OBS を終了後に {backup_dir}/app の内容を {install_dir} へ手動コピーしてください。"
            _write_state(updater_dir, final_state)
            _cleanup_staging_and_temp("", temp_runtime_dir, job_file_path)
            return final_state

        rb_proc = None
        try:
            restore_fn(install_dir, backup_dir, staged_entries=current_managed_entries)
            if _should_restart_server(owner_pid, is_alive_fn):
                rb_proc = start_server_fn(job)
                ok_rb, reason_rb = health_check_fn(
                    port,
                    target_version,
                    proc=rb_proc,
                    timeout_sec=health_timeout,
                )
                if not ok_rb:
                    raise RuntimeError(f"rollback_target_health_check_failed: {reason_rb}")
        except Exception as exc:
            stop_server_fn(rb_proc)
            try:
                restore_fn(install_dir, safety_dir, staged_entries=current_managed_entries)
                if _should_restart_server(owner_pid, is_alive_fn):
                    orig_proc = start_server_fn(job)
                    ok_orig, _ = health_check_fn(port, from_version, proc=orig_proc, timeout_sec=health_timeout)
                    if not ok_orig:
                        raise RuntimeError("safety_restore_health_check_failed")
            except Exception as exc2:
                final_state = {
                    **base_state,
                    "phase": "rollback_failed",
                    "subphase": "failed",
                    "error_code": "manual_rollback_failed",
                    "error_message": f"ロールバックと退避復元の両方に失敗しました: {type(exc).__name__}",
                    "rollback_error": f"{type(exc2).__name__}: {exc2}",
                    "backup_dir": backup_dir,
                    "safety_backup_dir": safety_dir,
                    "recovery_instructions": (
                        f"バックアップ（{backup_dir}/app および {safety_dir}/app）は削除せず保持されています。"
                        f"OBS を終了し、いずれかの内容を {install_dir} へ手動コピーしてください。"
                    ),
                }
                _write_state(updater_dir, final_state)
                _cleanup_staging_and_temp("", temp_runtime_dir, job_file_path)
                return final_state

            try:
                _remove_tree_safe(safety_dir)
            except OSError:
                pass
            final_state = {
                **base_state,
                "phase": "rolled_back",
                "subphase": "done",
                "error_code": "manual_rollback_reverted",
                "error_message": f"バックアップ（v{target_version}）へのロールバックに失敗したため現行版（v{from_version}）を維持しました: {type(exc).__name__}",
                "backup_dir": backup_dir,
            }
            _write_state(updater_dir, final_state)
            _cleanup_staging_and_temp("", temp_runtime_dir, job_file_path)
            return final_state

        try:
            _remove_tree_safe(safety_dir)
        except OSError:
            pass
        final_state = {
            **base_state,
            "phase": "rolled_back",
            "subphase": "done",
            "rolled_back_at": _utc_now_iso(),
            "backup_dir": backup_dir,
            "message": f"バックアップ（v{target_version}）へのロールバックが完了しました。",
        }
        _write_state(updater_dir, final_state)
        _prune_backups_standalone(
            backups_dir,
            max_generations=int(job.get("max_backup_generations") or DEFAULT_MAX_BACKUP_GENERATIONS),
            protected_dirs=(backup_dir,),
        )
        _cleanup_staging_and_temp("", temp_runtime_dir, job_file_path)
        return final_state
    finally:
        _release_lock(updater_dir, expected_pid=helper_pid)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OBS_Widgets detached self-updater helper")
    parser.add_argument("--job-file", required=True, help="Path to updater job JSON")
    args = parser.parse_args(argv)
    job_path = _norm_abs(args.job_file)
    with open(job_path, "r", encoding="utf-8") as fh:
        job = json.load(fh)
    mode = str(job.get("mode") or "apply")
    if mode == "rollback":
        result = run_rollback_job(job, job_file_path=job_path)
    else:
        result = run_apply_job(job, job_file_path=job_path)
    phase = str(result.get("phase") or "")
    return 0 if phase in ("completed", "rolled_back") else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

#!/usr/bin/env python3
"""
Issue #153: 設定保存先の一本化と data/ 集約の回帰テスト。

検証項目:
- DATA_DIR 解決 (既定 BASE_DIR/data、OBS_WIDGETS_DATA_DIR 上書き、resolve_data_file / resolve_log_dir)
- 新規環境で data/ 配下に設定・状態・ログ・画像が保存されること
- 旧ファイル/旧ディレクトリのみ存在する環境で初回移行され、旧が .migrated に退避され以後 data/ のみ参照すること
- 両方存在する異常系で data/ が正本として勝ち、旧ファイル/旧ディレクトリが上書きされず退避されること
- 移行失敗時の元ファイル保護、および data/twitch_config.json 破損時の 409 と data/ 側 .corrupt 保護
- extensions._RESERVED_STATIC_NAMES の data 予約、および静的配信 /data/... / *.migrated の 403 遮断
- OBS 共通設定の CLIENT_WRITABLE 化・型/件数/長さ検証・副作用なし拒否
- env-config.local.js 移行 (migrate_env_local_to_config) と env-config.local.js 不在時の /api/config + shared/env-config.js 疎通
"""

import contextlib
import http.client
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from server import away_reactors  # noqa: E402
from server import comment_viewer_users  # noqa: E402
from server import config as server_config  # noqa: E402
from server import event_log  # noqa: E402
from server import extensions as server_extensions  # noqa: E402
from server import feed_log  # noqa: E402
from server import handler as server_handler  # noqa: E402
from server import pngtuber_audio  # noqa: E402
from server import subtitle_mute_link  # noqa: E402
from server import voice_command  # noqa: E402
from server import youtube_live_api  # noqa: E402


_MINIMAL_PNG = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
    b"\x00\x00\x00\nIDATx\x9cc`\x00\x00\x00\x02\x00\x01\xe2!\xbc3"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _http_request(port, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    resp = None
    try:
        req_headers = dict(headers or {})
        payload = body
        if isinstance(body, dict):
            payload = json.dumps(body).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=payload, headers=req_headers)
        resp = conn.getresponse()
        raw = resp.read()
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, raw
    finally:
        if resp is not None:
            resp.close()
        conn.close()


class TestDataDirResolutionAndMigration(unittest.TestCase):
    def test_resolve_data_dir_default_and_env_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 1. .git もマーカーもないソース/一時ディレクトリ -> <base_dir>/data
            self.assertEqual(
                server_config.resolve_data_dir(base_dir=tmp, environ={}),
                os.path.join(tmp, "data"),
            )
            self.assertEqual(
                server_config.resolve_data_dir(
                    base_dir=tmp, environ={server_config.ENV_DATA_DIR: "   "}
                ),
                os.path.join(tmp, "data"),
            )
            custom_abs = os.path.join(tmp, "custom_data")
            self.assertEqual(
                server_config.resolve_data_dir(
                    base_dir=tmp, environ={server_config.ENV_DATA_DIR: custom_abs}
                ),
                os.path.normpath(custom_abs),
            )
            self.assertEqual(
                server_config.resolve_data_dir(
                    base_dir=tmp, environ={server_config.ENV_DATA_DIR: "rel/data_dir"}
                ),
                os.path.normpath(os.path.join(tmp, "rel", "data_dir")),
            )

    def test_resolve_data_dir_externalization_and_git_protection(self):
        win_users = "C:\\" + "Users"
        mac_users = "/" + "Users"
        lin_home = "/" + "home"
        # 1. 配布パッケージ環境 (.obs-widgets-package.json 存在・.git 不在) の各 OS 標準データ領域
        with tempfile.TemporaryDirectory() as pkg_dir:
            marker_path = os.path.join(pkg_dir, server_config.PACKAGE_MARKER_FILENAME)
            with open(marker_path, "w", encoding="utf-8") as fh:
                json.dump({"package": "obs-widgets", "version": "1.4.0"}, fh)

            # Windows (%APPDATA%\OBS_Widgets\data および USERPROFILE フォールバック)
            win_appdata = win_users + r"\テスト ユーザー\AppData\Roaming"
            win_info = server_config.resolve_data_dir_info(
                base_dir=pkg_dir,
                environ={"APPDATA": win_appdata},
                platform="win32",
            )
            self.assertEqual(
                win_info["data_dir"],
                win_appdata + r"\OBS_Widgets\data",
            )
            self.assertEqual(win_info["install_mode"], "package")
            self.assertEqual(win_info["data_dir_mode"], "package_external")
            self.assertTrue(win_info["self_update_supported"])
            self.assertEqual(win_info["self_update_disabled_reason"], "")

            win_profile = win_users + r"\SampleUser"
            win_fallback = server_config.resolve_data_dir(
                base_dir=pkg_dir,
                environ={"USERPROFILE": win_profile},
                platform="win32",
            )
            self.assertEqual(
                win_fallback,
                win_profile + r"\AppData\Roaming\OBS_Widgets\data",
            )

            # macOS (~/Library/Application Support/OBS_Widgets/data)
            mac_home = mac_users + "/sample"
            mac_info = server_config.resolve_data_dir_info(
                base_dir=pkg_dir,
                environ={"HOME": mac_home},
                platform="darwin",
            )
            self.assertEqual(
                mac_info["data_dir"],
                mac_home + "/Library/Application Support/OBS_Widgets/data",
            )
            self.assertTrue(mac_info["self_update_supported"])

            # Linux ($XDG_DATA_HOME 優先、相対パスは無視して $HOME/.local/share フォールバック)
            lin_user_home = lin_home + "/sample"
            linux_xdg = server_config.resolve_data_dir(
                base_dir=pkg_dir,
                environ={"XDG_DATA_HOME": "/var/lib/xdg_data", "HOME": lin_user_home},
                platform="linux",
            )
            self.assertEqual(linux_xdg, "/var/lib/xdg_data/OBS_Widgets/data")

            linux_rel_xdg = server_config.resolve_data_dir(
                base_dir=pkg_dir,
                environ={"XDG_DATA_HOME": "relative/xdg", "HOME": lin_user_home},
                platform="linux",
            )
            self.assertEqual(linux_rel_xdg, lin_user_home + "/.local/share/OBS_Widgets/data")

            # OBS_WIDGETS_DATA_DIR は配布パッケージ環境でも最優先
            win_override = server_config.resolve_data_dir_info(
                base_dir=pkg_dir,
                environ={
                    "APPDATA": win_profile + r"\AppData\Roaming",
                    "OBS_WIDGETS_DATA_DIR": r"D:\OBS_Custom\data",
                },
                platform="win32",
            )
            self.assertEqual(win_override["data_dir"], r"D:\OBS_Custom\data")
            self.assertEqual(win_override["data_dir_mode"], "env")
            self.assertTrue(win_override["self_update_supported"])

            # 2. .git 存在時 (ディレクトリまたは submodule ファイル) はマーカーがあっても <base_dir>/data + 自己更新無効
            os.makedirs(os.path.join(pkg_dir, ".git"))
            dev_info = server_config.resolve_data_dir_info(
                base_dir=pkg_dir,
                environ={"APPDATA": win_profile + r"\AppData\Roaming", "HOME": mac_home},
                platform="darwin",
            )
            self.assertEqual(dev_info["data_dir"], os.path.join(pkg_dir, "data"))
            self.assertEqual(dev_info["install_mode"], "dev")
            self.assertEqual(dev_info["data_dir_mode"], "dev_local")
            self.assertFalse(dev_info["self_update_supported"])
            self.assertEqual(dev_info["self_update_disabled_reason"], "dev_git_worktree")

    def test_resolve_data_file_and_log_dir_migration_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = os.path.join(tmp, "data")
            legacy_cfg = os.path.join(tmp, "sample.json")
            with open(legacy_cfg, "w", encoding="utf-8") as f:
                f.write('{"k": "from_legacy"}')

            resolved = server_config.resolve_data_file(
                "sample.json", data_dir=data_dir, legacy_path=legacy_cfg
            )
            self.assertEqual(resolved, os.path.join(data_dir, "sample.json"))
            self.assertTrue(os.path.isfile(resolved))
            self.assertFalse(os.path.exists(legacy_cfg))
            self.assertTrue(os.path.isfile(legacy_cfg + ".migrated"))
            with open(resolved, "r", encoding="utf-8") as f:
                self.assertEqual(json.load(f), {"k": "from_legacy"})

            # ログディレクトリ移行
            legacy_logs = os.path.join(tmp, "logs")
            os.makedirs(legacy_logs)
            with open(os.path.join(legacy_logs, "event-20260101.jsonl"), "w", encoding="utf-8") as f:
                f.write('{"tag": "old"}\n')
            resolved_logs = server_config.resolve_log_dir(
                data_dir=data_dir, legacy_dir=legacy_logs
            )
            self.assertEqual(resolved_logs, os.path.join(data_dir, "logs"))
            self.assertTrue(os.path.isfile(os.path.join(resolved_logs, "event-20260101.jsonl")))
            self.assertFalse(os.path.exists(legacy_logs))
            self.assertTrue(os.path.isdir(legacy_logs + ".migrated"))

    def test_both_exist_data_wins_and_legacy_backed_up_without_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = os.path.join(tmp, "data")
            os.makedirs(data_dir)
            target = os.path.join(data_dir, "twitch_config.json")
            legacy = os.path.join(tmp, "twitch_config.json")

            with open(target, "w", encoding="utf-8") as f:
                json.dump({"channel_name": "data_canonical"}, f)
            with open(legacy, "w", encoding="utf-8") as f:
                json.dump({"channel_name": "legacy_stale"}, f)

            result = server_config.migrate_legacy_file(legacy, target)
            self.assertEqual(result, "deduplicated")
            # data/ 側が正本として上書きされない
            with open(target, "r", encoding="utf-8") as f:
                self.assertEqual(json.load(f), {"channel_name": "data_canonical"})
            # 旧ファイルは退避され併存解消
            self.assertFalse(os.path.exists(legacy))
            self.assertTrue(os.path.isfile(legacy + ".migrated"))
            with open(legacy + ".migrated", "r", encoding="utf-8") as f:
                self.assertEqual(json.load(f), {"channel_name": "legacy_stale"})

            # 既に .migrated が存在する状態で再発生しても既存退避を上書きしない
            with open(legacy, "w", encoding="utf-8") as f:
                json.dump({"channel_name": "legacy_second"}, f)
            result2 = server_config.migrate_legacy_file(legacy, target)
            self.assertEqual(result2, "deduplicated")
            self.assertFalse(os.path.exists(legacy))
            with open(legacy + ".migrated", "r", encoding="utf-8") as f:
                self.assertEqual(json.load(f), {"channel_name": "legacy_stale"})
            migrated_files = [
                n for n in os.listdir(tmp) if n.startswith("twitch_config.json.migrated-")
            ]
            self.assertEqual(len(migrated_files), 1)

    def test_both_dirs_exist_data_dir_wins_and_legacy_dir_backed_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_certs = os.path.join(tmp, "data", "certs")
            legacy_certs = os.path.join(tmp, "certs")
            os.makedirs(data_certs)
            os.makedirs(legacy_certs)
            with open(os.path.join(data_certs, "tls-cert.pem"), "w", encoding="utf-8") as f:
                f.write("DATA-CERT")
            with open(os.path.join(legacy_certs, "tls-cert.pem"), "w", encoding="utf-8") as f:
                f.write("LEGACY-CERT")

            res = server_config.migrate_legacy_dir(legacy_certs, data_certs)
            self.assertEqual(res, "deduplicated")
            with open(os.path.join(data_certs, "tls-cert.pem"), "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), "DATA-CERT")
            self.assertFalse(os.path.exists(legacy_certs))
            self.assertTrue(os.path.isdir(legacy_certs + ".migrated"))
            with open(os.path.join(legacy_certs + ".migrated", "tls-cert.pem"), "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), "LEGACY-CERT")

    def test_migration_copy_failure_preserves_legacy_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            legacy = os.path.join(tmp, "twitch_config.json")
            target = os.path.join(tmp, "data", "twitch_config.json")
            with open(legacy, "w", encoding="utf-8") as f:
                f.write('{"client_id": "preserve-me"}')

            with mock.patch.object(
                server_config, "_atomic_copy_file", side_effect=OSError("disk full")
            ):
                res = server_config.migrate_legacy_file(legacy, target)
            self.assertEqual(res, "error")
            self.assertTrue(os.path.isfile(legacy))
            self.assertFalse(os.path.exists(legacy + ".migrated"))
            self.assertFalse(os.path.exists(target))
            with open(legacy, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), '{"client_id": "preserve-me"}')


class TestModulesDataConsolidation(unittest.TestCase):
    def test_new_env_writes_to_data_dir_and_logs(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = os.path.join(tmp, "data")
            cfg_file = os.path.join(data_dir, "twitch_config.json")
            log_dir = os.path.join(data_dir, "logs")
            users_file = os.path.join(data_dir, "comment_viewer_users.json")
            vc_file = os.path.join(data_dir, "voice_command_config.json")
            sml_file = os.path.join(data_dir, "subtitle_mute_link_state.json")
            away_file = os.path.join(data_dir, "away_mic_mute_state.json")
            pt_cfg = os.path.join(data_dir, "pngtuber_config.json")
            pt_imgs = os.path.join(data_dir, "pngtuber_images")
            yt_state = os.path.join(data_dir, "youtube_api_state.json")

            orig_cfg_cache = dict(server_config._CONFIG_CACHE)
            orig_vc_cache = dict(voice_command._CONFIG_CACHE)
            orig_pt_cache = dict(pngtuber_audio._CONFIG_CACHE)
            orig_pruned = event_log._pruned
            try:
                with contextlib.ExitStack() as stack:
                    for obj, attr, val in (
                        (server_config, "CONFIG_FILE", cfg_file),
                        (server_config, "_DEFAULT_CONFIG_FILE", cfg_file),
                        (server_config, "LEGACY_CONFIG_FILE", os.path.join(tmp, "twitch_config.json")),
                        (event_log, "LOG_DIR", log_dir),
                        (event_log, "_DEFAULT_LOG_DIR", log_dir),
                        (event_log, "_LEGACY_LOG_DIR", os.path.join(tmp, "logs")),
                        (feed_log, "LOG_DIR", log_dir),
                        (feed_log, "_DEFAULT_LOG_DIR", log_dir),
                        (feed_log, "_LEGACY_LOG_DIR", os.path.join(tmp, "logs")),
                        (comment_viewer_users, "USERS_FILE", users_file),
                        (comment_viewer_users, "_DEFAULT_USERS_FILE", users_file),
                        (comment_viewer_users, "_LEGACY_USERS_FILE", os.path.join(tmp, "comment_viewer_users.json")),
                        (voice_command, "VOICE_COMMAND_CONFIG_FILE", vc_file),
                        (voice_command, "_DEFAULT_VOICE_COMMAND_CONFIG_FILE", vc_file),
                        (voice_command, "_LEGACY_VOICE_COMMAND_CONFIG_FILE", os.path.join(tmp, "voice_command_config.json")),
                        (subtitle_mute_link, "STATE_FILE", sml_file),
                        (subtitle_mute_link, "_DEFAULT_STATE_FILE", sml_file),
                        (subtitle_mute_link, "_LEGACY_STATE_FILE", os.path.join(tmp, "subtitle_mute_link_state.json")),
                        (away_reactors, "AWAY_MIC_MUTE_STATE_FILE", away_file),
                        (away_reactors, "_DEFAULT_AWAY_MIC_MUTE_STATE_FILE", away_file),
                        (away_reactors, "_LEGACY_AWAY_MIC_MUTE_STATE_FILE", os.path.join(tmp, "away_mic_mute_state.json")),
                        (pngtuber_audio, "PNGTUBER_CONFIG_FILE", pt_cfg),
                        (pngtuber_audio, "_DEFAULT_PNGTUBER_CONFIG_FILE", pt_cfg),
                        (pngtuber_audio, "LEGACY_PNGTUBER_CONFIG_FILE", os.path.join(tmp, "pngtuber_config.json")),
                        (pngtuber_audio, "PNGTUBER_IMAGES_DIR", pt_imgs),
                        (pngtuber_audio, "_DEFAULT_PNGTUBER_IMAGES_DIR", pt_imgs),
                        (pngtuber_audio, "LEGACY_PNGTUBER_IMAGES_DIR", os.path.join(tmp, "PngTuber", "images")),
                        (youtube_live_api, "YOUTUBE_API_STATE_FILE", yt_state),
                        (youtube_live_api, "_DEFAULT_YOUTUBE_API_STATE_FILE", yt_state),
                        (youtube_live_api, "_LEGACY_YOUTUBE_API_STATE_FILE", os.path.join(tmp, "youtube_api_state.json")),
                    ):
                        stack.enter_context(mock.patch.object(obj, attr, val))
                    server_config._CONFIG_CACHE.update({"key": None, "value": None, "status": None})
                    voice_command._CONFIG_CACHE.update({"key": None, "value": None})
                    pngtuber_audio._CONFIG_CACHE.update({"key": None, "value": None})
                    event_log._pruned = False

                    server_config.save_twitch_config({"channel_name": "fresh_channel"})
                    self.assertTrue(os.path.isfile(cfg_file))

                    event_log.log_event("test.fresh", {"ok": True})
                    self.assertTrue(any(n.startswith("event-") for n in os.listdir(log_dir)))

                    comment_viewer_users.clear_seen_message_ids_for_test()
                    comment_viewer_users.record_visit("twitch", "tester1", "Tester 1", "msg-1")
                    self.assertTrue(os.path.isfile(users_file))

                    voice_command.save_voice_command_config({"enabled": True})
                    self.assertTrue(os.path.isfile(vc_file))

                    subtitle_mute_link.save_hidden_state([
                        {"scene_name": "S1", "scene_item_id": 1, "source_name": "Sub"}
                    ])
                    self.assertTrue(os.path.isfile(sml_file))

                    away_reactors.save_mic_mute_state("Mic A")
                    self.assertTrue(os.path.isfile(away_file))

                    pngtuber_audio.save_pngtuber_image_upload(
                        "mouth_open_eye_open", "avatar.png", _MINIMAL_PNG
                    )
                    self.assertTrue(os.path.isfile(pt_cfg))
                    self.assertTrue(os.path.isfile(os.path.join(pt_imgs, "avatar.png")))
                    self.assertEqual(pngtuber_audio.list_pngtuber_images(), ["images/avatar.png"])
                    client_cfg = pngtuber_audio.get_pngtuber_client_config()
                    self.assertTrue(
                        client_cfg["images"]["mouth_open_eye_open"].startswith("/api/pngtuber/image/mouth_open_eye_open")
                    )

                    youtube_live_api._write_state_atomic({"version": 1, "refresh_token": ""})
                    self.assertTrue(os.path.isfile(yt_state))
            finally:
                server_config._CONFIG_CACHE.clear()
                server_config._CONFIG_CACHE.update(orig_cfg_cache)
                voice_command._CONFIG_CACHE.clear()
                voice_command._CONFIG_CACHE.update(orig_vc_cache)
                pngtuber_audio._CONFIG_CACHE.clear()
                pngtuber_audio._CONFIG_CACHE.update(orig_pt_cache)
                event_log._pruned = orig_pruned

    def test_legacy_only_migrates_and_then_reads_data_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = os.path.join(tmp, "data")
            cfg_file = os.path.join(data_dir, "twitch_config.json")
            legacy_cfg = os.path.join(tmp, "twitch_config.json")
            with open(legacy_cfg, "w", encoding="utf-8") as f:
                json.dump({"channel_name": "legacy_ch", "obs_password": "pw1"}, f)

            orig_cache = dict(server_config._CONFIG_CACHE)
            try:
                with mock.patch.object(server_config, "CONFIG_FILE", cfg_file), \
                     mock.patch.object(server_config, "_DEFAULT_CONFIG_FILE", cfg_file), \
                     mock.patch.object(server_config, "LEGACY_CONFIG_FILE", legacy_cfg):
                    server_config._CONFIG_CACHE.update({"key": None, "value": None, "status": None})
                    loaded = server_config.load_twitch_config()
                    self.assertEqual(loaded["channel_name"], "legacy_ch")
                    self.assertEqual(loaded["obs_password"], "pw1")
                    self.assertTrue(os.path.isfile(cfg_file))
                    self.assertFalse(os.path.exists(legacy_cfg))
                    self.assertTrue(os.path.isfile(legacy_cfg + ".migrated"))

                    # 以後は data/ のみ読み書きされる
                    server_config.save_twitch_config({"channel_name": "updated_in_data"})
                    with open(cfg_file, "r", encoding="utf-8") as f:
                        self.assertEqual(json.load(f)["channel_name"], "updated_in_data")
                    with open(legacy_cfg + ".migrated", "r", encoding="utf-8") as f:
                        self.assertEqual(json.load(f)["channel_name"], "legacy_ch")
            finally:
                server_config._CONFIG_CACHE.clear()
                server_config._CONFIG_CACHE.update(orig_cache)

    def test_pngtuber_legacy_images_migrate_to_data_pngtuber_images(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = os.path.join(tmp, "data")
            pt_cfg = os.path.join(data_dir, "pngtuber_config.json")
            pt_imgs = os.path.join(data_dir, "pngtuber_images")
            legacy_imgs = os.path.join(tmp, "PngTuber", "images")
            os.makedirs(legacy_imgs)
            with open(os.path.join(legacy_imgs, "mouth_open_eye_open.png"), "wb") as f:
                f.write(_MINIMAL_PNG)

            orig_cache = dict(pngtuber_audio._CONFIG_CACHE)
            try:
                with mock.patch.object(pngtuber_audio, "PNGTUBER_CONFIG_FILE", pt_cfg), \
                     mock.patch.object(pngtuber_audio, "_DEFAULT_PNGTUBER_CONFIG_FILE", pt_cfg), \
                     mock.patch.object(pngtuber_audio, "LEGACY_PNGTUBER_CONFIG_FILE", os.path.join(tmp, "pngtuber_config.json")), \
                     mock.patch.object(pngtuber_audio, "PNGTUBER_IMAGES_DIR", pt_imgs), \
                     mock.patch.object(pngtuber_audio, "_DEFAULT_PNGTUBER_IMAGES_DIR", pt_imgs), \
                     mock.patch.object(pngtuber_audio, "LEGACY_PNGTUBER_IMAGES_DIR", legacy_imgs):
                    pngtuber_audio._CONFIG_CACHE.update({"key": None, "value": None})
                    found = pngtuber_audio.list_pngtuber_images()
                    self.assertEqual(found, ["images/mouth_open_eye_open.png"])
                    self.assertTrue(os.path.isfile(os.path.join(pt_imgs, "mouth_open_eye_open.png")))
                    self.assertFalse(os.path.exists(legacy_imgs))
                    self.assertTrue(os.path.isdir(legacy_imgs + ".migrated"))

                    resolved_path, ctype = pngtuber_audio.resolve_pngtuber_image_file("mouth_open_eye_open")
                    self.assertEqual(resolved_path, os.path.realpath(os.path.join(pt_imgs, "mouth_open_eye_open.png")))
                    self.assertEqual(ctype, "image/png")
            finally:
                pngtuber_audio._CONFIG_CACHE.clear()
                pngtuber_audio._CONFIG_CACHE.update(orig_cache)


class TestStaticProtectionAndObsConfigHttp(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.data_dir = os.path.join(self.tmpdir.name, "data")
        os.makedirs(self.data_dir, exist_ok=True)
        self.cfg_path = os.path.join(self.data_dir, "twitch_config.json")
        self.missing_env_local = os.path.join(self.tmpdir.name, "nonexistent-env-config.local.js")
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "client_id": "test-cid",
                    "access_token": "test-at",
                    "broadcaster_id": "12345",
                    "channel_name": "test_ch",
                    "api_token": "secret-token-153",
                    "obs_password": "server-only-obs-pw",
                    "obs_ws_port": 4466,
                    "streamer_name": "配信者テスト",
                    "pngtuber_source_name": "アバターソース",
                    "obs_scene_names": {"starting": "待機シーン", "liveMain": "本番シーン"},
                    "obs_media_sources": {"bgm": "BGMトラック"},
                    "obs_filter_names": {"bgmFadeIn": "フェードイン"},
                    "obs_audio_sources": {"desktop": "デスクトップ"},
                },
                f,
            )

        self._orig_cfg_cache = dict(server_config._CONFIG_CACHE)
        self._orig_pw_cache = dict(server_config._ENV_LOCAL_CACHE)
        self._orig_names_cache = dict(server_config._ENV_LOCAL_NAMES_CACHE)
        self._patches = [
            mock.patch.object(server_config, "CONFIG_FILE", self.cfg_path),
            mock.patch.object(server_config, "_DEFAULT_CONFIG_FILE", self.cfg_path),
            mock.patch.object(server_config, "LEGACY_CONFIG_FILE", os.path.join(self.tmpdir.name, "twitch_config.json")),
            mock.patch.object(server_config, "ENV_LOCAL_JS_FILE", self.missing_env_local),
        ]
        for p in self._patches:
            p.start()
        server_config._CONFIG_CACHE.update({"key": None, "value": None, "status": None})
        server_config._ENV_LOCAL_CACHE.update({"key": None, "password": ""})
        server_config._ENV_LOCAL_NAMES_CACHE.update({"key": None, "value": None})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), server_handler.UnifiedWidgetHandler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        for p in reversed(self._patches):
            p.stop()
        server_config._CONFIG_CACHE.clear()
        server_config._CONFIG_CACHE.update(self._orig_cfg_cache)
        server_config._ENV_LOCAL_CACHE.clear()
        server_config._ENV_LOCAL_CACHE.update(self._orig_pw_cache)
        server_config._ENV_LOCAL_NAMES_CACHE.clear()
        server_config._ENV_LOCAL_NAMES_CACHE.update(self._orig_names_cache)
        self.tmpdir.cleanup()

    def test_data_dir_and_migrated_files_blocked_with_403(self):
        self.assertIn("data", server_extensions._RESERVED_STATIC_NAMES)
        with tempfile.TemporaryDirectory() as ext_tmp:
            os.makedirs(os.path.join(ext_tmp, "data"))
            with open(os.path.join(ext_tmp, "data", "secret.txt"), "w", encoding="utf-8") as f:
                f.write("nope")
            mounts = server_extensions.discover_static_mounts(REPO_ROOT, ext_tmp)
            self.assertNotIn("data", mounts)

        for path in (
            "/data/twitch_config.json",
            "/data/certs/tls-key.pem",
            "/data/logs/event-20260101.jsonl",
            "/data/pngtuber_images/avatar.png",
            "/data/",
            "/twitch_config.json.migrated",
            "/shared/env-config.local.js.migrated",
            "/shared/env-config.local.js.migrated-20261215010203",
            "/PngTuber/images.migrated/a.png",
            "/PngTuber/images.migrated-20261215010203/a.png",
            "/PngTuber/images.migrated-20261215010203-1/sub/a.png",
        ):
            for method in ("GET", "HEAD"):
                status, _, body = _http_request(self.port, method, path)
                self.assertEqual(status, 403, f"{method} {path} must be 403")
                if method == "HEAD":
                    self.assertEqual(body, b"")

    def test_corrupt_data_config_returns_409_and_creates_corrupt_in_data_dir(self):
        broken_text = '{\n  "client_id": "broken",\n  invalid\n}\n'
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            f.write(broken_text)
        server_config._CONFIG_CACHE.update({"key": None, "value": None, "status": None})

        status, _, raw = _http_request(
            self.port,
            "POST",
            "/api/twitch/save-config",
            body={"streamer_name": "should-fail"},
        )
        self.assertEqual(status, 409)
        body = json.loads(raw.decode("utf-8"))
        self.assertEqual(body["code"], "config_corrupt")
        self.assertTrue(os.path.isfile(self.cfg_path + ".corrupt"))
        with open(self.cfg_path, "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), broken_text)

    def test_obs_config_save_validation_and_delivery_without_env_local_js(self):
        # env-config.local.js が存在しないこと
        self.assertFalse(os.path.exists(self.missing_env_local))

        # 1. GET /api/config でサーバー設定がそのまま届く
        status, _, raw = _http_request(self.port, "GET", "/api/config")
        self.assertEqual(status, 200)
        cfg = json.loads(raw.decode("utf-8"))
        self.assertEqual(cfg["obs_password"], "server-only-obs-pw")
        self.assertEqual(cfg["obs_ws_port"], 4466)
        self.assertEqual(cfg["streamer_name"], "配信者テスト")
        self.assertEqual(cfg["pngtuber_source_name"], "アバターソース")
        self.assertEqual(cfg["obs_scene_names"], {"starting": "待機シーン", "liveMain": "本番シーン"})
        self.assertEqual(cfg["obs_media_sources"], {"bgm": "BGMトラック"})
        self.assertEqual(cfg["obs_filter_names"], {"bgmFadeIn": "フェードイン"})
        self.assertEqual(cfg["obs_audio_sources"], {"desktop": "デスクトップ"})

        # 2. POST /api/twitch/save-config で正常更新できる
        update_payload = {
            "obs_ws_port": 4477,
            "streamer_name": "新しい配信者",
            "obs_password": "new-obs-password",
            "obs_scene_names": {"starting": "新待機", "liveMain": "新メイン"},
            "obs_media_sources": {"bgm": "新BGM"},
            "obs_filter_names": {"bgmFadeOut": "新フェードアウト"},
            "obs_audio_sources": {"desktop": "新デスクトップ"},
        }
        with mock.patch.object(
            server_handler, "validate_twitch_token", return_value={"valid": False}
        ):
            st_save, _, _ = _http_request(
                self.port, "POST", "/api/twitch/save-config", body=update_payload
            )
        self.assertEqual(st_save, 200)
        with open(self.cfg_path, "r", encoding="utf-8") as f:
            saved_disk = json.load(f)
        self.assertEqual(saved_disk["obs_ws_port"], 4477)
        self.assertEqual(saved_disk["streamer_name"], "新しい配信者")
        self.assertEqual(saved_disk["obs_password"], "new-obs-password")
        self.assertEqual(saved_disk["obs_scene_names"], {"starting": "新待機", "liveMain": "新メイン"})

        # 3. 不正値はすべて 400 で拒否され、ファイルに副作用がないこと
        too_many_entries = {f"k{i}": "v" for i in range(65)}
        invalid_payloads = [
            {"obs_ws_port": 0},
            {"obs_ws_port": 65536},
            {"obs_ws_port": "4455"},
            {"obs_ws_port": True},
            {"obs_scene_names": ["not-a-dict"]},
            {"obs_scene_names": too_many_entries},
            {"obs_scene_names": {"": "empty-key"}},
            {"obs_scene_names": {"__proto__": "pollute"}},
            {"obs_scene_names": {"k" * 65: "long-key"}},
            {"obs_scene_names": {"k": "v" * 201}},
            {"obs_scene_names": {"k": 123}},
            {"obs_scene_names": {"k": "bad\nval"}},
            {"streamer_name": 123},
            {"streamer_name": "a" * 101},
            {"streamer_name": "bad\r\nname"},
            {"obs_password": 123},
            {"obs_password": "p" * 257},
            {"obs_password": "bad\npw"},
        ]
        for bad in invalid_payloads:
            with self.subTest(bad=bad):
                st_bad, _, _ = _http_request(
                    self.port, "POST", "/api/twitch/save-config", body=bad
                )
                self.assertEqual(st_bad, 400)
                with open(self.cfg_path, "r", encoding="utf-8") as f:
                    self.assertEqual(json.load(f), saved_disk)

    def test_migrate_env_local_to_config_preserves_existing_and_handles_corrupt(self):
        env_js = os.path.join(self.tmpdir.name, "env-config.local.js")
        with open(env_js, "w", encoding="utf-8") as f:
            f.write(
                "window.OBS_LOCAL_ENV = {\n"
                "  OBS_DEFAULT_PASSWORD: 'from-env-pw',\n"
                "  OBS_DEFAULT_PORT: 4488,\n"
                "  STREAMER_NAME: 'EnvStreamer',\n"
                "  PNGTUBER_SOURCE_NAME: 'EnvAvatar',\n"
                "  OBS_SCENE_NAMES: { starting: 'EnvStart', ending: 'EnvEnd' },\n"
                "};\n"
            )

        # 既存 twitch_config.json に starting はあるが ending は無い状態
        res = server_config.migrate_env_local_to_config(env_file=env_js)
        self.assertEqual(res, "migrated")
        self.assertFalse(os.path.exists(env_js))
        self.assertTrue(os.path.isfile(env_js + ".migrated"))
        loaded = server_config.load_twitch_config()
        # 既存サーバー設定は上書きされない
        self.assertEqual(loaded["obs_password"], "server-only-obs-pw")
        self.assertEqual(loaded["obs_ws_port"], 4466)
        self.assertEqual(loaded["streamer_name"], "配信者テスト")
        self.assertEqual(loaded["obs_scene_names"]["starting"], "待機シーン")
        # 未設定キーのみ補完される
        self.assertEqual(loaded["obs_scene_names"]["ending"], "EnvEnd")

        # 破損時は env-config.local.js に触れずスキップする
        with open(env_js, "w", encoding="utf-8") as f:
            f.write("window.OBS_LOCAL_ENV = { OBS_DEFAULT_PASSWORD: 'keep-me' };\n")
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            f.write("{ broken json")
        server_config._CONFIG_CACHE.update({"key": None, "value": None, "status": None})
        res_corrupt = server_config.migrate_env_local_to_config(env_file=env_js)
        self.assertEqual(res_corrupt, "skipped_corrupt")
        self.assertTrue(os.path.isfile(env_js))

    def test_missing_env_local_js_returns_200_stub_for_localhost_and_403_for_lan(self):
        shared_dir = os.path.join(self.tmpdir.name, "shared")
        os.makedirs(shared_dir, exist_ok=True)
        env_local_path = os.path.join(shared_dir, "env-config.local.js")
        self.assertFalse(os.path.exists(env_local_path))

        with mock.patch.object(server_handler, "BASE_DIR", self.tmpdir.name):
            # 1. localhost + 不在: GET / HEAD ともに 200 JS スタブ (Issue #177)
            status_get, headers_get, body_get = _http_request(
                self.port, "GET", "/shared/env-config.local.js"
            )
            self.assertEqual(status_get, 200)
            self.assertIn("application/javascript", headers_get.get("content-type", ""))
            self.assertTrue(body_get.startswith(b"//"))

            status_head, headers_head, body_head = _http_request(
                self.port, "HEAD", "/shared/env-config.local.js"
            )
            self.assertEqual(status_head, 200)
            self.assertIn("application/javascript", headers_head.get("content-type", ""))
            self.assertEqual(body_head, b"")

            # 2. LAN + 不在: 従来どおり GET / HEAD ともに 403
            with mock.patch.object(
                server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False
            ):
                for method in ("GET", "HEAD"):
                    st_lan, _, body_lan = _http_request(
                        self.port, method, "/shared/env-config.local.js"
                    )
                    self.assertEqual(st_lan, 403, f"LAN {method} should stay 403")
                    if method == "HEAD":
                        self.assertEqual(body_lan, b"")

            # 3. localhost + 実ファイル存在: スタブではなく実ファイルを返す
            custom_js = b"window.OBS_LOCAL_ENV = { STREAMER_NAME: 'CustomLocal' };\n"
            with open(env_local_path, "wb") as f:
                f.write(custom_js)
            status_real, _, body_real = _http_request(
                self.port, "GET", "/shared/env-config.local.js"
            )
            self.assertEqual(status_real, 200)
            self.assertEqual(body_real, custom_js)


class TestEnvConfigJsWithoutLocalJs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if shutil.which("node") is None:
            raise unittest.SkipTest("node is not installed")

    def test_env_config_js_receives_obs_names_password_port_without_local_js(self):
        script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');
const code = fs.readFileSync('shared/env-config.js', 'utf8');

(async () => {
  const ctx = {
    console,
    URL,
    location: {
      protocol: 'http:',
      hostname: 'localhost',
      host: 'localhost:8080',
      origin: 'http://localhost:8080',
      href: 'http://localhost:8080/CommentViewer/index.html',
    },
    localStorage: { getItem: () => null },
    fetch: async () => ({
      ok: true,
      status: 200,
      json: async () => ({
        status: 'ok',
        obs_password: 'pw-from-server-json',
        obs_ws_port: 4499,
        streamer_name: 'サーバー配信者',
        channel_name: 'twitch_ch',
        pngtuber_source_name: 'サーバーアバター',
        obs_scene_names: { starting: '待機', liveMain: '配信' },
        obs_media_sources: { bgm: 'BGMメイン' },
        obs_filter_names: { bgmFadeIn: 'フェードイン' },
        obs_audio_sources: { desktop: 'デスクトップ音声' },
      }),
    }),
  };
  ctx.window = ctx;
  // env-config.local.js 不在: window.OBS_LOCAL_ENV 未定義のまま読み込む
  vm.runInNewContext(code, ctx);
  const env = ctx.window.OBSWidgetsEnv;
  await env.configReady;
  assert.strictEqual(env.configStatus, 'ok');
  assert.strictEqual(env.OBS_DEFAULT_PASSWORD, 'pw-from-server-json');
  assert.strictEqual(env.OBS_DEFAULT_PORT, 4499);
  assert.strictEqual(env.OBS_DEFAULT_ADDRESS, 'ws://localhost:4499');
  assert.deepStrictEqual(Array.from(env.OBS_FALLBACK_ADDRESSES), ['ws://127.0.0.1:4499', 'ws://localhost:4499']);
  assert.strictEqual(ctx.window.OBS_LOCAL_ENV.STREAMER_NAME, 'サーバー配信者');
  assert.strictEqual(env.PNGTUBER_SOURCE_NAME, 'サーバーアバター');
  assert.strictEqual(env.OBS_MEDIA_SOURCES.pngtuber, 'サーバーアバター');
  assert.strictEqual(env.OBS_SCENE_NAMES.starting, '待機');
  assert.strictEqual(env.OBS_SCENE_NAMES.liveMain, '配信');
  assert.strictEqual(env.OBS_MEDIA_SOURCES.bgm, 'BGMメイン');
  assert.strictEqual(env.OBS_FILTER_NAMES.bgmFadeIn, 'フェードイン');
  assert.strictEqual(env.OBS_AUDIO_SOURCES.desktop, 'デスクトップ音声');
})().catch((e) => { console.error(e); process.exit(1); });
"""
        proc = subprocess.run(
            ["node", "-e", script],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        self.assertEqual(proc.returncode, 0, f"node failed:\n{proc.stdout}\n{proc.stderr}")


class TestAuditRound1Regressions(unittest.TestCase):
    def test_migrate_legacy_dir_mid_failure_cleans_staging_and_retries_without_loss(self):
        with tempfile.TemporaryDirectory() as tmp:
            legacy_dir = os.path.join(tmp, "PngTuber", "images")
            target_dir = os.path.join(tmp, "data", "pngtuber_images")
            os.makedirs(os.path.join(legacy_dir, "sub"), exist_ok=True)
            with open(os.path.join(legacy_dir, "a.png"), "wb") as f:
                f.write(_MINIMAL_PNG)
            with open(os.path.join(legacy_dir, "sub", "b.png"), "wb") as f:
                f.write(_MINIMAL_PNG + b"extra")

            orig_copy = server_config._atomic_copy_file
            call_count = {"n": 0}

            def fail_on_second(src, dst):
                call_count["n"] += 1
                if call_count["n"] == 2:
                    raise OSError("simulated disk full")
                return orig_copy(src, dst)

            stderr_buf = io.StringIO()
            with mock.patch.object(server_config, "_atomic_copy_file", side_effect=fail_on_second), \
                    contextlib.redirect_stderr(stderr_buf):
                res1 = server_config.migrate_legacy_dir(legacy_dir, target_dir)

            self.assertEqual(res1, "error")
            self.assertFalse(os.path.exists(target_dir))
            self.assertTrue(os.path.isdir(legacy_dir))
            self.assertFalse(os.path.exists(legacy_dir + ".migrated"))
            # ステージング一時ディレクトリが残留していないこと
            data_parent = os.path.join(tmp, "data")
            if os.path.isdir(data_parent):
                leftovers = [name for name in os.listdir(data_parent) if ".migrate.tmp." in name]
                self.assertEqual(leftovers, [])

            # 障害解消後の再実行で全ファイル欠損なく移行されること
            res2 = server_config.migrate_legacy_dir(legacy_dir, target_dir)
            self.assertEqual(res2, "migrated")
            self.assertFalse(os.path.exists(legacy_dir))
            self.assertTrue(os.path.isdir(legacy_dir + ".migrated"))
            with open(os.path.join(target_dir, "a.png"), "rb") as f:
                self.assertEqual(f.read(), _MINIMAL_PNG)
            with open(os.path.join(target_dir, "sub", "b.png"), "rb") as f:
                self.assertEqual(f.read(), _MINIMAL_PNG + b"extra")

    def test_migrate_legacy_dir_handles_existing_empty_target_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            legacy_dir = os.path.join(tmp, "logs")
            target_dir = os.path.join(tmp, "data", "logs")
            os.makedirs(legacy_dir, exist_ok=True)
            os.makedirs(os.path.join(target_dir, "empty_sub"), exist_ok=True)
            with open(os.path.join(legacy_dir, "event-20261215.jsonl"), "w", encoding="utf-8") as f:
                f.write('{"event":"ok"}\n')

            res = server_config.migrate_legacy_dir(legacy_dir, target_dir)
            self.assertEqual(res, "migrated")
            self.assertFalse(os.path.exists(legacy_dir))
            self.assertTrue(os.path.isdir(legacy_dir + ".migrated"))
            self.assertTrue(os.path.isfile(os.path.join(target_dir, "event-20261215.jsonl")))
            leftovers = [
                name for name in os.listdir(os.path.join(tmp, "data"))
                if ".migrate.tmp." in name or ".empty" in name
            ]
            self.assertEqual(leftovers, [])

    def test_save_twitch_config_raise_on_error_and_env_migration_preserves_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "data", "twitch_config.json")
            env_js = os.path.join(tmp, "env-config.local.js")
            with open(env_js, "w", encoding="utf-8") as f:
                f.write("window.OBS_LOCAL_ENV = { OBS_DEFAULT_PASSWORD: 'keep-pw' };\n")

            orig_cfg = server_config.CONFIG_FILE
            orig_cache = dict(server_config._CONFIG_CACHE)
            try:
                server_config.CONFIG_FILE = cfg_path
                server_config._CONFIG_CACHE.update({"key": None, "value": None, "status": None})

                # 既定 (raise_on_error=False) は従来互換で例外を送出しない
                with mock.patch.object(os, "replace", side_effect=OSError("disk full")):
                    server_config.save_twitch_config({"obs_password": "pw"})

                # raise_on_error=True は例外を送出する
                with mock.patch.object(os, "replace", side_effect=OSError("disk full")):
                    with self.assertRaises(OSError):
                        server_config.save_twitch_config(
                            {"obs_password": "pw"}, raise_on_error=True
                        )

                # migrate_env_local_to_config は保存失敗時に error を返し元ファイルを保持する
                stderr_buf = io.StringIO()
                with mock.patch.object(os, "replace", side_effect=OSError("disk full")), \
                        contextlib.redirect_stderr(stderr_buf):
                    res = server_config.migrate_env_local_to_config(env_file=env_js)

                self.assertEqual(res, "error")
                self.assertTrue(os.path.isfile(env_js))
                self.assertFalse(os.path.exists(env_js + ".migrated"))
                self.assertIn("保持", stderr_buf.getvalue())
            finally:
                server_config.CONFIG_FILE = orig_cfg
                server_config._CONFIG_CACHE.clear()
                server_config._CONFIG_CACHE.update(orig_cache)

    def test_migrate_env_local_validation_error_logs_stderr_and_preserves_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "data", "twitch_config.json")
            os.makedirs(os.path.dirname(cfg_path), exist_ok=True)
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump({"channel_name": "orig_ch"}, f)

            env_js = os.path.join(tmp, "env-config.local.js")
            with open(env_js, "w", encoding="utf-8") as f:
                f.write(
                    "window.OBS_LOCAL_ENV = {\n"
                    "  OBS_DEFAULT_PASSWORD: 'should-not-partial-save',\n"
                    "  OBS_SCENE_NAMES: { __proto__: 'bad', starting: 'Start' },\n"
                    "};\n"
                )

            orig_cfg = server_config.CONFIG_FILE
            orig_cache = dict(server_config._CONFIG_CACHE)
            try:
                server_config.CONFIG_FILE = cfg_path
                server_config._CONFIG_CACHE.update({"key": None, "value": None, "status": None})

                stderr_buf = io.StringIO()
                with contextlib.redirect_stderr(stderr_buf):
                    res = server_config.migrate_env_local_to_config(env_file=env_js)

                self.assertEqual(res, "error")
                self.assertIn("obs_scene_names", stderr_buf.getvalue())
                self.assertIn("予約キー", stderr_buf.getvalue())
                self.assertTrue(os.path.isfile(env_js))
                self.assertFalse(os.path.exists(env_js + ".migrated"))
                with open(cfg_path, "r", encoding="utf-8") as f:
                    saved = json.load(f)
                self.assertEqual(saved, {"channel_name": "orig_ch"})
            finally:
                server_config.CONFIG_FILE = orig_cfg
                server_config._CONFIG_CACHE.clear()
                server_config._CONFIG_CACHE.update(orig_cache)

    def test_static_403_blocks_migrated_dirs_and_timestamped_migrated_paths(self):
        handler = server_handler.UnifiedWidgetHandler.__new__(server_handler.UnifiedWidgetHandler)
        handler.client_address = ("127.0.0.1", 50000)

        blocked_paths = [
            "/PngTuber/images.migrated/a.png",
            "/PngTuber/images.migrated-20261215010203/a.png",
            "/PngTuber/images.migrated-20261215010203-1/sub/a.png",
            "/shared/env-config.local.js.migrated",
            "/shared/env-config.local.js.migrated-20261215010203",
            "/shared/env-config.local.js.migrated-20261215010203-1",
            "/PngTuber/foo.png.migrated-20261215010203",
        ]
        for p in blocked_paths:
            with self.subTest(path=p):
                self.assertTrue(handler._is_static_blocked(p))
                self.assertFalse(handler._is_static_request_allowed(p))

        # 通常パスは遮断されないこと
        for allowed in ("/PngTuber/index.html", "/shared/env-config.js"):
            with self.subTest(allowed=allowed):
                self.assertFalse(handler._is_static_blocked(allowed))

    def test_importing_server_config_does_not_trigger_migration(self):
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copytree(
                os.path.join(REPO_ROOT, "server"),
                os.path.join(tmp, "server"),
                ignore=shutil.ignore_patterns("__pycache__", "test_*.py"),
            )
            legacy_cfg = os.path.join(tmp, "twitch_config.json")
            with open(legacy_cfg, "w", encoding="utf-8") as f:
                json.dump({"channel_name": "import_test_ch"}, f)
            legacy_certs = os.path.join(tmp, "certs")
            os.makedirs(legacy_certs, exist_ok=True)
            with open(os.path.join(legacy_certs, "tls-cert.pem"), "w", encoding="utf-8") as f:
                f.write("cert")
            with open(os.path.join(legacy_certs, "tls-key.pem"), "w", encoding="utf-8") as f:
                f.write("key")

            # import のみでは移行が発火しないこと
            proc_import = subprocess.run(
                [sys.executable, "-c", "import server.config"],
                cwd=tmp,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(proc_import.returncode, 0, proc_import.stderr)
            self.assertTrue(os.path.isfile(legacy_cfg))
            self.assertFalse(os.path.exists(os.path.join(tmp, "data", "twitch_config.json")))
            self.assertTrue(os.path.isdir(legacy_certs))
            self.assertFalse(os.path.exists(os.path.join(tmp, "data", "certs")))

            # 明示的な利用経路 (load_twitch_config / ensure_tls_certs_migrated) では移行されること
            proc_use = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "import server.config as c; c.ensure_tls_certs_migrated(); "
                    "assert c.load_twitch_config()['channel_name'] == 'import_test_ch'",
                ],
                cwd=tmp,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(proc_use.returncode, 0, proc_use.stderr)
            self.assertFalse(os.path.exists(legacy_cfg))
            self.assertTrue(os.path.isfile(legacy_cfg + ".migrated"))
            self.assertTrue(os.path.isfile(os.path.join(tmp, "data", "twitch_config.json")))
            self.assertFalse(os.path.exists(legacy_certs))
            self.assertTrue(os.path.isdir(legacy_certs + ".migrated"))
            self.assertTrue(os.path.isfile(os.path.join(tmp, "data", "certs", "tls-cert.pem")))


if __name__ == "__main__":
    unittest.main()

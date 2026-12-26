#!/usr/bin/env python3
"""旧 data/ 候補検出・プレビュー・承認制原子移行と 3 重認可ガードの単体テスト (Issue #231 Phase 1)。"""

import http.client
import json
import os
import shutil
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

from server import config as server_config  # noqa: E402
from server import data_migration  # noqa: E402
from server import handler as server_handler  # noqa: E402


_MINIMAL_PNG = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
    b"\x00\x00\x00\nIDATx\x9cc`\x00\x00\x00\x02\x00\x01\xe2!\xbc3"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)

_FAKE_SECRETS = (
    "SUPER_SECRET_TWITCH_CLIENT_SECRET_231",
    "SUPER_SECRET_TWITCH_ACCESS_TOKEN_231",
    "SUPER_SECRET_TWITCH_REFRESH_TOKEN_231",
    "SUPER_SECRET_OBS_PASSWORD_231",
    "SUPER_SECRET_TC_SECRET_231",
    "SUPER_SECRET_TC_TOKEN_231",
    "SUPER_SECRET_API_TOKEN_231",
    "SUPER_SECRET_YT_CLIENT_SECRET_231",
    "SUPER_SECRET_TLS_PRIVATE_KEY_231",
)


def _populate_rich_legacy_data(data_dir: str, *, mtime: float | None = None) -> None:
    os.makedirs(os.path.join(data_dir, "pngtuber_images"), exist_ok=True)
    os.makedirs(os.path.join(data_dir, "certs"), exist_ok=True)
    os.makedirs(os.path.join(data_dir, "logs"), exist_ok=True)

    cfg_path = os.path.join(data_dir, "twitch_config.json")
    with open(cfg_path, "w", encoding="utf-8") as fh:
        json.dump(
            {
                "channel_name": "migrated_streamer",
                "streamer_name": "移行配信者",
                "obs_ws_port": 4466,
                "wizard_completed": True,
                "client_id": "cid-migrated",
                "client_secret": _FAKE_SECRETS[0],
                "access_token": _FAKE_SECRETS[1],
                "refresh_token": _FAKE_SECRETS[2],
                "obs_password": _FAKE_SECRETS[3],
                "twitcasting_client_secret": _FAKE_SECRETS[4],
                "twitcasting_access_token": _FAKE_SECRETS[5],
                "api_token": _FAKE_SECRETS[6],
            },
            fh,
        )
    with open(os.path.join(data_dir, "pngtuber_config.json"), "w", encoding="utf-8") as fh:
        json.dump({"threshold": 0.15}, fh)
    with open(os.path.join(data_dir, "pngtuber_images", "open.png"), "wb") as fh:
        fh.write(_MINIMAL_PNG)
    with open(os.path.join(data_dir, "pngtuber_images", "closed.png"), "wb") as fh:
        fh.write(_MINIMAL_PNG)
    with open(os.path.join(data_dir, "stream_prep.json"), "w", encoding="utf-8") as fh:
        json.dump({"version": 1, "presets": [{"id": "p1", "label": "雑談"}]}, fh)
    with open(
        os.path.join(data_dir, "youtube_api_client_secret.json"), "w", encoding="utf-8"
    ) as fh:
        json.dump({"web": {"client_id": "yt-cid", "client_secret": _FAKE_SECRETS[7]}}, fh)
    with open(os.path.join(data_dir, "youtube_api_state.json"), "w", encoding="utf-8") as fh:
        json.dump({"refresh_token": _FAKE_SECRETS[7]}, fh)
    with open(os.path.join(data_dir, "voice_command_config.json"), "w", encoding="utf-8") as fh:
        json.dump({"enabled": True}, fh)
    with open(os.path.join(data_dir, "comment_viewer_users.json"), "w", encoding="utf-8") as fh:
        json.dump({"twitch:user1": {"call_name": "ユーザー1"}}, fh)
    with open(os.path.join(data_dir, "away_mic_mute_state.json"), "w", encoding="utf-8") as fh:
        json.dump({"muted_input": "Mic"}, fh)
    with open(
        os.path.join(data_dir, "subtitle_mute_link_state.json"), "w", encoding="utf-8"
    ) as fh:
        json.dump({"items": []}, fh)
    with open(os.path.join(data_dir, "certs", "tls-cert.pem"), "w", encoding="utf-8") as fh:
        fh.write("-----BEGIN CERTIFICATE-----\nFAKECERT\n-----END CERTIFICATE-----\n")
    with open(os.path.join(data_dir, "certs", "tls-key.pem"), "w", encoding="utf-8") as fh:
        fh.write(f"DUMMY_TLS_KEY_PAYLOAD:{_FAKE_SECRETS[8]}\n")
    with open(os.path.join(data_dir, "logs", "server.log"), "w", encoding="utf-8") as fh:
        fh.write("legacy server log line\n")
    with open(os.path.join(data_dir, "logs", "event-20261220.jsonl"), "w", encoding="utf-8") as fh:
        fh.write('{"event":"legacy"}\n')

    if mtime is not None:
        os.utime(cfg_path, (mtime, mtime))


def _http_raw_request(port, method, path, *, body=None, headers=None, extra_header_tuples=()):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    resp = None
    try:
        payload = body
        hdr_list = list((headers or {}).items()) + list(extra_header_tuples)
        if isinstance(body, (dict, list)):
            payload = json.dumps(body).encode("utf-8")
            if not any(k.lower() == "content-type" for k, _ in hdr_list):
                hdr_list.append(("Content-Type", "application/json"))
        if payload is not None and not any(k.lower() == "content-length" for k, _ in hdr_list):
            hdr_list.append(("Content-Length", str(len(payload))))
        conn.putrequest(method, path)
        for k, v in hdr_list:
            conn.putheader(k, v)
        conn.endheaders(payload)
        resp = conn.getresponse()
        raw = resp.read()
        resp_hdrs = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, resp_hdrs, raw
    finally:
        if resp is not None:
            resp.close()
        conn.close()


class TestDataMigrationBackend(unittest.TestCase):
    def test_production_default_args_and_self_exclusion(self):
        # 本番経路 (デフォルト引数 base_dir=None, target_data_dir=None) を検証 (REVIEW_PITFALLS T7)
        with tempfile.TemporaryDirectory() as tmp:
            base = os.path.join(tmp, "obs-widgets")
            ext_data = os.path.join(tmp, "appdata", "OBS_Widgets", "data")
            sibling_old = os.path.join(tmp, "obs-widgets-v1.3.1-win64", "data")
            os.makedirs(base)
            _populate_rich_legacy_data(sibling_old, mtime=1766600000.0)

            with (
                mock.patch.object(server_config, "BASE_DIR", base),
                mock.patch.object(server_config, "DATA_DIR", ext_data),
            ):
                self.assertFalse(data_migration.target_has_existing_user_data())
                cands = data_migration.discover_migration_candidates()
                self.assertEqual(len(cands), 1)
                self.assertEqual(cands[0]["path"], os.path.abspath(sibling_old))

                # 開発環境 (DATA_DIR == <BASE_DIR>/data) では自分自身を移行候補に出さない
                local_data = os.path.join(base, "data")
                _populate_rich_legacy_data(local_data, mtime=1766600100.0)
                with mock.patch.object(server_config, "DATA_DIR", local_data):
                    cands_dev = data_migration.discover_migration_candidates()
                    self.assertNotIn(
                        os.path.abspath(local_data),
                        [c["path"] for c in cands_dev],
                    )

    def test_candidate_discovery_depth_symlink_sorting_and_secret_non_exposure(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent = os.path.join(tmp, "apps")
            current_base = os.path.join(parent, "obs-widgets")
            ext_target = os.path.join(tmp, "external_data")
            os.makedirs(current_base)

            # 候補 A: 同一フォルダ内旧 data/ (古い mtime)
            cand_same = os.path.join(current_base, "data")
            _populate_rich_legacy_data(cand_same, mtime=1766500000.0)

            # 候補 B: 兄弟 obs-widgets-v1.3.1-win64/data (最新 mtime)
            cand_newer = os.path.join(parent, "obs-widgets-v1.3.1-win64", "data")
            _populate_rich_legacy_data(cand_newer, mtime=1766700000.0)

            # 候補 C: 兄弟 OBS_Widgets_backup/data (twitch_config 無し・pngtuber のみ、中間 mtime + 移行済マーカーあり)
            cand_mid = os.path.join(parent, "OBS_Widgets_backup", "data")
            os.makedirs(os.path.join(cand_mid, "pngtuber_images"), exist_ok=True)
            img_path = os.path.join(cand_mid, "pngtuber_images", "only.png")
            with open(img_path, "wb") as fh:
                fh.write(_MINIMAL_PNG)
            os.utime(img_path, (1766600000.0, 1766600000.0))
            with open(
                os.path.join(cand_mid, data_migration.EXTERNAL_MIGRATION_MARKER),
                "w",
                encoding="utf-8",
            ) as fh:
                json.dump({"migrated_at": "2026-12-25T12:00:00Z", "target_data_dir": ext_target}, fh)

            # 除外対象 1: 名前対象外の兄弟フォルダ
            unrelated = os.path.join(parent, "other-app", "data")
            _populate_rich_legacy_data(unrelated, mtime=1766800000.0)

            # 除外対象 2: 深度 2 のネストフォルダ
            nested_deep = os.path.join(parent, "obs-widgets-archive", "sub", "obs-widgets-v1.0.0", "data")
            _populate_rich_legacy_data(nested_deep, mtime=1766800000.0)

            # 除外対象 3: ログしか無い空稼働フォルダ
            logs_only = os.path.join(parent, "obs-widgets-empty", "data", "logs")
            os.makedirs(logs_only, exist_ok=True)
            with open(os.path.join(logs_only, "server.log"), "w", encoding="utf-8") as fh:
                fh.write("boot\n")

            # 除外対象 4: シンボリックリンクの兄弟フォルダおよび data 内 symlink
            sym_target = os.path.join(tmp, "outside_secret_data")
            _populate_rich_legacy_data(sym_target, mtime=1766900000.0)
            try:
                os.symlink(
                    os.path.dirname(sym_target),
                    os.path.join(parent, "obs-widgets-symlink"),
                )
                cand_with_inner_sym = os.path.join(parent, "obs-widgets-innersym", "data")
                _populate_rich_legacy_data(cand_with_inner_sym, mtime=1766900000.0)
                os.symlink(
                    os.path.join(sym_target, "twitch_config.json"),
                    os.path.join(cand_with_inner_sym, "pngtuber_images", "sneak.png"),
                )
            except (AttributeError, NotImplementedError, OSError):
                pass

            found = data_migration.discover_migration_candidates(
                base_dir=current_base,
                target_data_dir=ext_target,
            )
            self.assertEqual(
                [c["path"] for c in found],
                [
                    os.path.abspath(cand_newer),
                    os.path.abspath(cand_mid),
                    os.path.abspath(cand_same),
                ],
            )
            self.assertFalse(found[0]["already_migrated"])
            self.assertTrue(found[1]["already_migrated"])
            self.assertEqual(found[1]["migrated_at"], "2026-12-25T12:00:00Z")
            self.assertEqual(found[0]["summary"]["pngtuber_image_count"], 2)
            self.assertTrue(found[0]["summary"]["has_twitch_config"])
            self.assertTrue(found[0]["summary"]["has_credentials"])
            self.assertTrue(found[0]["summary"]["has_stream_prep"])
            self.assertTrue(found[0]["summary"]["has_youtube_integration"])
            self.assertTrue(found[0]["summary"]["has_tls_certs"])
            self.assertEqual(found[0]["summary"]["log_file_count"], 2)

            # 秘密値が一切露出していないこと
            serialized = json.dumps(found, ensure_ascii=False)
            for secret in _FAKE_SECRETS:
                self.assertNotIn(secret, serialized)
            self.assertNotIn("migrated_streamer", serialized)

    def test_corrupt_candidate_config_reports_warning_and_recovers_after_repair_st2(self):
        with tempfile.TemporaryDirectory() as tmp:
            cand = os.path.join(tmp, "obs-widgets-v1.3.0", "data")
            target = os.path.join(tmp, "external_data")
            os.makedirs(cand)
            cfg_path = os.path.join(cand, "twitch_config.json")

            for bad_bytes in (b"{broken json", b"\xff\xfe\x00", b'["array-root"]'):
                with open(cfg_path, "wb") as fh:
                    fh.write(bad_bytes)
                info = data_migration.inspect_data_dir_candidate(cand)
                self.assertTrue(info["config_corrupt"])
                self.assertTrue(bool(info["config_warning"]))
                self.assertTrue(info["has_credentials"])

                # 破損中は取り込みを拒否し副作用なし
                with self.assertRaises(data_migration.DataMigrationCorruptSourceError):
                    data_migration.import_legacy_data_dir(cand, target_data_dir=target)
                self.assertFalse(os.path.exists(target))
                self.assertFalse(
                    os.path.exists(os.path.join(cand, data_migration.EXTERNAL_MIGRATION_MARKER))
                )

            # 修復後は破損フラグが残らず正常に取り込めること (ST-2)
            with open(cfg_path, "w", encoding="utf-8") as fh:
                json.dump({"channel_name": "repaired_ch"}, fh)
            info_fixed = data_migration.inspect_data_dir_candidate(cand)
            self.assertFalse(info_fixed["config_corrupt"])
            self.assertEqual(info_fixed["config_warning"], "")

            imported = data_migration.import_legacy_data_dir(cand, target_data_dir=target)
            self.assertEqual(imported["status"], "imported")
            with open(os.path.join(target, "twitch_config.json"), "r", encoding="utf-8") as fh:
                self.assertEqual(json.load(fh)["channel_name"], "repaired_ch")

    def test_manual_path_validation_boundaries_without_side_effects(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "external_data")
            os.makedirs(target, exist_ok=True)
            valid_pkg_root = os.path.join(tmp, "manual_old_folder")
            valid_data = os.path.join(valid_pkg_root, "data")
            _populate_rich_legacy_data(valid_data)

            # 旧ルートフォルダ指定でも <old>/data へ解決されること
            self.assertEqual(
                data_migration.validate_and_resolve_manual_source_path(
                    valid_pkg_root, target_data_dir=target
                ),
                os.path.abspath(valid_data),
            )

            empty_dir = os.path.join(tmp, "empty_folder")
            os.makedirs(empty_dir)
            file_only = os.path.join(tmp, "plain.txt")
            with open(file_only, "w", encoding="utf-8") as fh:
                fh.write("hello")

            bad_inputs = [
                (None, data_migration.DataMigrationError),
                (123, data_migration.DataMigrationError),
                ("", data_migration.DataMigrationError),
                ("   ", data_migration.DataMigrationError),
                (valid_data + "\x00", data_migration.DataMigrationError),
                (valid_data + "\n", data_migration.DataMigrationError),
                ("relative/data", data_migration.DataMigrationError),
                (os.path.join(valid_pkg_root, "..", "manual_old_folder", "data"), data_migration.DataMigrationError),
                (os.path.join(tmp, "no_such_dir"), data_migration.DataMigrationNotFoundError),
                (file_only, data_migration.DataMigrationError),
                (empty_dir, data_migration.DataMigrationError),
                (target, data_migration.DataMigrationError),
                (tmp, data_migration.DataMigrationError),
            ]
            for raw, expected_exc in bad_inputs:
                with self.subTest(raw=raw):
                    with self.assertRaises(expected_exc):
                        data_migration.validate_and_resolve_manual_source_path(
                            raw, target_data_dir=target
                        )
            self.assertEqual(os.listdir(target), [])

    def test_atomic_import_handles_bootstrap_token_active_log_conflict_409_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            src_data = os.path.join(tmp, "obs-widgets-v1.3.1", "data")
            dst_data = os.path.join(tmp, "external_data")
            _populate_rich_legacy_data(src_data)

            # 1. 初回管理画面起動相当: dst_data に稼働中 logs/server.log と
            #    get_or_create_api_token() が自動生成した未設定 twitch_config.json がある状態
            os.makedirs(os.path.join(dst_data, "logs"), exist_ok=True)
            active_log = os.path.join(dst_data, "logs", "server.log")
            with open(active_log, "w", encoding="utf-8") as fh:
                fh.write("current session log\n")

            dst_cfg = os.path.join(dst_data, "twitch_config.json")
            orig_cfg = server_config.CONFIG_FILE
            orig_default_cfg = server_config._DEFAULT_CONFIG_FILE
            orig_cache = dict(server_config._CONFIG_CACHE)
            try:
                server_config.CONFIG_FILE = dst_cfg
                server_config._DEFAULT_CONFIG_FILE = dst_cfg
                server_config._CONFIG_CACHE.update({"key": None, "value": None, "status": None})
                boot_token = server_config.get_or_create_api_token()
                self.assertTrue(bool(boot_token))
                self.assertTrue(os.path.isfile(dst_cfg))
                # 自動生成トークンのみなら未設定と判定されること
                self.assertFalse(data_migration.target_has_existing_user_data(dst_data))

                # ステージング途中の I/O 失敗時は dst_data / src_data ともに無傷でロールバックされること
                with open(dst_cfg, "rb") as fh:
                    before_cfg_bytes = fh.read()
                with mock.patch.object(
                    data_migration,
                    "_write_bytes_synced",
                    side_effect=OSError("simulated disk full"),
                ):
                    with self.assertRaises(OSError):
                        data_migration.import_legacy_data_dir(src_data, target_data_dir=dst_data)
                with open(dst_cfg, "rb") as fh:
                    self.assertEqual(fh.read(), before_cfg_bytes)
                self.assertFalse(
                    os.path.exists(os.path.join(src_data, data_migration.EXTERNAL_MIGRATION_MARKER))
                )
                self.assertEqual(
                    [n for n in os.listdir(tmp) if n.startswith(".data_import_stage_")],
                    [],
                )

                # 2. 正常取り込み: 全ファイルコピー + 稼働中 server.log 保護 + 移行元保全 + マーカー作成
                res = data_migration.import_legacy_data_dir(src_data, target_data_dir=dst_data)
                self.assertEqual(res["status"], "imported")
                self.assertTrue(res["tls_certs_imported"])
                self.assertTrue(res["restart_recommended"])
                for secret in _FAKE_SECRETS:
                    self.assertNotIn(secret, json.dumps(res, ensure_ascii=False))

                # 稼働中 server.log は上書きされず、旧 server.log は server.imported.log へ保全
                with open(active_log, "r", encoding="utf-8") as fh:
                    self.assertEqual(fh.read(), "current session log\n")
                with open(
                    os.path.join(dst_data, "logs", "server.imported.log"), "r", encoding="utf-8"
                ) as fh:
                    self.assertEqual(fh.read(), "legacy server log line\n")
                self.assertTrue(
                    os.path.isfile(os.path.join(dst_data, "pngtuber_images", "open.png"))
                )
                self.assertTrue(os.path.isfile(os.path.join(dst_data, "stream_prep.json")))
                self.assertTrue(os.path.isfile(os.path.join(dst_data, "certs", "tls-key.pem")))

                # 移行元ファイルは全て残存し、.migrated_to_external マーカーのみ追加されていること
                self.assertTrue(os.path.isfile(os.path.join(src_data, "twitch_config.json")))
                self.assertTrue(
                    os.path.isfile(os.path.join(src_data, "pngtuber_images", "open.png"))
                )
                marker_file = os.path.join(src_data, data_migration.EXTERNAL_MIGRATION_MARKER)
                self.assertTrue(os.path.isfile(marker_file))
                with open(marker_file, "r", encoding="utf-8") as fh:
                    marker_json = json.load(fh)
                self.assertEqual(marker_json["target_data_dir"], os.path.abspath(dst_data))
                for secret in _FAKE_SECRETS:
                    self.assertNotIn(secret, json.dumps(marker_json))

                # 3. 2 回目の取り込み（既存設定あり）は 409 で拒否され副作用がないこと
                self.assertTrue(data_migration.target_has_existing_user_data(dst_data))
                other_src = os.path.join(tmp, "obs-widgets-v1.2.0", "data")
                os.makedirs(other_src)
                with open(os.path.join(other_src, "twitch_config.json"), "w", encoding="utf-8") as fh:
                    json.dump({"channel_name": "must_not_overwrite"}, fh)

                with self.assertRaises(data_migration.DataMigrationConflictError):
                    data_migration.import_legacy_data_dir(other_src, target_data_dir=dst_data)
                with open(dst_cfg, "r", encoding="utf-8") as fh:
                    self.assertEqual(json.load(fh)["channel_name"], "migrated_streamer")
                self.assertFalse(
                    os.path.exists(os.path.join(other_src, data_migration.EXTERNAL_MIGRATION_MARKER))
                )
            finally:
                server_config.CONFIG_FILE = orig_cfg
                server_config._DEFAULT_CONFIG_FILE = orig_default_cfg
                server_config._CONFIG_CACHE.clear()
                server_config._CONFIG_CACHE.update(orig_cache)


class TestDataMigrationHttpEndpointsAndTripleGuard(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.parent_dir = os.path.join(self.tmpdir.name, "apps")
        self.base_dir = os.path.join(self.parent_dir, "obs-widgets")
        self.legacy_dir = os.path.join(self.parent_dir, "obs-widgets-v1.3.1-win64", "data")
        self.target_data_dir = os.path.join(self.tmpdir.name, "appdata", "OBS_Widgets", "data")
        os.makedirs(self.base_dir, exist_ok=True)
        os.makedirs(self.target_data_dir, exist_ok=True)
        _populate_rich_legacy_data(self.legacy_dir, mtime=1766700000.0)

        self.cfg_path = os.path.join(self.target_data_dir, "twitch_config.json")
        self._orig_cache = dict(server_config._CONFIG_CACHE)
        self._patches = [
            mock.patch.object(server_config, "BASE_DIR", self.base_dir),
            mock.patch.object(server_config, "DATA_DIR", self.target_data_dir),
            mock.patch.object(server_config, "CONFIG_FILE", self.cfg_path),
            mock.patch.object(server_config, "_DEFAULT_CONFIG_FILE", self.cfg_path),
            mock.patch.object(
                server_config,
                "LEGACY_CONFIG_FILE",
                os.path.join(self.base_dir, "twitch_config.json"),
            ),
            mock.patch.object(
                server_config,
                "ENV_LOCAL_JS_FILE",
                os.path.join(self.base_dir, "shared", "env-config.local.js"),
            ),
            mock.patch.object(server_handler, "BASE_DIR", self.base_dir),
            mock.patch.object(server_handler, "DATA_DIR", self.target_data_dir),
        ]
        for p in self._patches:
            p.start()
        server_config._CONFIG_CACHE.update({"key": None, "value": None, "status": None})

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
        server_config._CONFIG_CACHE.update(self._orig_cache)
        self.tmpdir.cleanup()

    def test_api_config_exposes_app_version_and_install_mode_without_paths(self):
        st, _, raw = _http_raw_request(self.port, "GET", "/api/config")
        self.assertEqual(st, 200)
        cfg = json.loads(raw.decode("utf-8"))
        self.assertEqual(cfg["status"], "ok")
        self.assertRegex(cfg["app_version"], r"^[0-9]+\.[0-9]+\.[0-9]+$")
        self.assertIn(cfg["install_mode"], ("dev", "package", "source"))
        self.assertIsInstance(cfg["self_update_supported"], bool)
        self.assertNotIn(self.target_data_dir, raw.decode("utf-8"))

    def test_static_guard_blocks_external_migration_marker_403(self):
        for method in ("GET", "HEAD"):
            st, _, body = _http_raw_request(
                self.port, method, "/data/.migrated_to_external"
            )
            self.assertEqual(st, 403)
            if method == "HEAD":
                self.assertEqual(body, b"")

    def test_candidates_read_endpoint_origin_multi_header_and_lan_guards(self):
        token = server_config.get_or_create_api_token()
        same_origin = f"http://127.0.0.1:{self.port}"

        # 1. Origin: null -> 403 + Connection: close
        st_null, hdr_null, _ = _http_raw_request(
            self.port,
            "GET",
            "/api/data-migration/candidates",
            headers={"Origin": "null", "X-Widget-Token": token},
        )
        self.assertEqual(st_null, 403)
        self.assertEqual(hdr_null.get("connection"), "close")

        # 2. 多値 Origin ヘッダに越境混入 (トークン所持でも拒否: 監査観点 1・2)
        st_multi, hdr_multi, _ = _http_raw_request(
            self.port,
            "GET",
            "/api/data-migration/candidates",
            headers={"X-Widget-Token": token},
            extra_header_tuples=[
                ("Origin", same_origin),
                ("Origin", "https://evil.example"),
            ],
        )
        self.assertEqual(st_multi, 403)
        self.assertEqual(hdr_multi.get("connection"), "close")

        # 3. LAN 未認証 -> 403 + Connection: close
        with mock.patch.object(
            server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False
        ):
            st_lan_no_tok, hdr_lan_no_tok, _ = _http_raw_request(
                self.port, "GET", "/api/data-migration/candidates"
            )
            self.assertEqual(st_lan_no_tok, 403)
            self.assertEqual(hdr_lan_no_tok.get("connection"), "close")

            # 4. LAN 有効トークン所持 -> 200 (ただし local_only=True でサーバー側フルパス非露出)
            st_lan_tok, _, raw_lan = _http_raw_request(
                self.port,
                "GET",
                "/api/data-migration/candidates",
                headers={"X-Widget-Token": token},
            )
            self.assertEqual(st_lan_tok, 200)
            lan_data = json.loads(raw_lan.decode("utf-8"))
            self.assertTrue(lan_data["local_only"])
            self.assertFalse(lan_data["can_import"])
            self.assertEqual(lan_data["candidates"], [])
            self.assertNotIn(self.legacy_dir, raw_lan.decode("utf-8"))

        # 5. localhost 正常取得 -> 候補検出・秘密値非露出
        st_ok, _, raw_ok = _http_raw_request(
            self.port,
            "GET",
            "/api/data-migration/candidates",
            headers={"Origin": same_origin},
        )
        self.assertEqual(st_ok, 200)
        ok_data = json.loads(raw_ok.decode("utf-8"))
        self.assertTrue(ok_data["can_import"])
        self.assertTrue(ok_data["auto_prompt"])
        self.assertEqual(len(ok_data["candidates"]), 1)
        self.assertEqual(ok_data["candidates"][0]["path"], os.path.abspath(self.legacy_dir))
        for secret in _FAKE_SECRETS:
            self.assertNotIn(secret, raw_ok.decode("utf-8"))

    def test_preview_and_import_triple_guard_rejections_have_no_side_effects(self):
        token = server_config.get_or_create_api_token()
        same_origin = f"http://127.0.0.1:{self.port}"
        with open(self.cfg_path, "rb") as fh:
            before_cfg = fh.read()

        for endpoint, payload in (
            ("/api/data-migration/preview", {"path": self.legacy_dir}),
            ("/api/data-migration/import", {"source_path": self.legacy_dir}),
        ):
            # 1. localhost でもトークン無し -> 401 + close
            st_no_tok, hdr_no_tok, _ = _http_raw_request(
                self.port, "POST", endpoint, body=payload
            )
            self.assertEqual(st_no_tok, 401)
            self.assertEqual(hdr_no_tok.get("connection"), "close")

            # 2. localhost + 誤トークン -> 401 + close
            st_bad_tok, hdr_bad_tok, _ = _http_raw_request(
                self.port,
                "POST",
                endpoint,
                body=payload,
                headers={"X-Widget-Token": "wrong-token"},
            )
            self.assertEqual(st_bad_tok, 401)
            self.assertEqual(hdr_bad_tok.get("connection"), "close")

            # 3. Origin: null (トークンありでも 403 + close)
            st_null, hdr_null, _ = _http_raw_request(
                self.port,
                "POST",
                endpoint,
                body=payload,
                headers={"Origin": "null", "X-Widget-Token": token},
            )
            self.assertEqual(st_null, 403)
            self.assertEqual(hdr_null.get("connection"), "close")

            # 4. 越境 Origin および多値 Origin 混入 (トークンありでも 403 + close)
            st_cross, hdr_cross, _ = _http_raw_request(
                self.port,
                "POST",
                endpoint,
                body=payload,
                headers={"X-Widget-Token": token},
                extra_header_tuples=[
                    ("Origin", same_origin),
                    ("Origin", "https://attacker.example"),
                ],
            )
            self.assertEqual(st_cross, 403)
            self.assertEqual(hdr_cross.get("connection"), "close")

            # 5. LAN 他端末発信 (有効トークン所持 + 同一 Origin でも 403 + close)
            with mock.patch.object(
                server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False
            ):
                st_lan, hdr_lan, _ = _http_raw_request(
                    self.port,
                    "POST",
                    endpoint,
                    body=payload,
                    headers={"Origin": same_origin, "X-Widget-Token": token},
                )
                self.assertEqual(st_lan, 403)
                self.assertEqual(hdr_lan.get("connection"), "close")

            # 6. 非 JSON Content-Type -> 415
            st_415, _, _ = _http_raw_request(
                self.port,
                "POST",
                endpoint,
                body=b"source_path=foo",
                headers={"Content-Type": "text/plain", "X-Widget-Token": token},
            )
            self.assertEqual(st_415, 415)

        # 全拒否ケースを通じて移行先・移行元に一切の副作用がないこと
        with open(self.cfg_path, "rb") as fh:
            self.assertEqual(fh.read(), before_cfg)
        self.assertFalse(
            os.path.exists(
                os.path.join(self.legacy_dir, data_migration.EXTERNAL_MIGRATION_MARKER)
            )
        )
        self.assertFalse(
            os.path.exists(os.path.join(self.target_data_dir, "stream_prep.json"))
        )

    def test_preview_import_cache_sync_and_409_conflict_end_to_end(self):
        token = server_config.get_or_create_api_token()
        same_origin = f"http://127.0.0.1:{self.port}"
        auth_headers = {"Origin": same_origin, "X-Widget-Token": token}

        # 1. 手動パスプレビュー (旧展開ルート指定でも data/ へ解決)
        st_prev, _, raw_prev = _http_raw_request(
            self.port,
            "POST",
            "/api/data-migration/preview",
            body={"path": os.path.dirname(self.legacy_dir)},
            headers=auth_headers,
        )
        self.assertEqual(st_prev, 200)
        prev_json = json.loads(raw_prev.decode("utf-8"))
        self.assertTrue(prev_json["can_import"])
        self.assertEqual(prev_json["candidate"]["path"], os.path.abspath(self.legacy_dir))
        for secret in _FAKE_SECRETS:
            self.assertNotIn(secret, raw_prev.decode("utf-8"))

        # 2. 承認取り込み実行
        st_imp, _, raw_imp = _http_raw_request(
            self.port,
            "POST",
            "/api/data-migration/import",
            body={"source_path": self.legacy_dir},
            headers=auth_headers,
        )
        self.assertEqual(st_imp, 200)
        imp_json = json.loads(raw_imp.decode("utf-8"))
        self.assertEqual(imp_json["status"], "imported")
        self.assertTrue(
            os.path.isfile(
                os.path.join(self.legacy_dir, data_migration.EXTERNAL_MIGRATION_MARKER)
            )
        )

        # 3. 取り込み直後の GET /api/config でサーバーキャッシュが即時更新されていること (状態の再同期)
        st_cfg, _, raw_cfg = _http_raw_request(self.port, "GET", "/api/config")
        self.assertEqual(st_cfg, 200)
        cfg = json.loads(raw_cfg.decode("utf-8"))
        self.assertEqual(cfg["channel_name"], "migrated_streamer")
        self.assertEqual(cfg["streamer_name"], "移行配信者")
        self.assertEqual(cfg["obs_ws_port"], 4466)
        self.assertTrue(cfg["wizard_completed"])

        # 4. 移行後の api_token は取り込んだ旧 api_token に切り替わっており、再実行は 409 拒否されること
        st_new_tok, _, raw_new_tok = _http_raw_request(
            self.port, "GET", "/api/auth/token", headers={"Origin": same_origin}
        )
        self.assertEqual(st_new_tok, 200)
        migrated_tok = json.loads(raw_new_tok.decode("utf-8"))["api_token"]
        self.assertEqual(migrated_tok, _FAKE_SECRETS[6])

        st_409, _, raw_409 = _http_raw_request(
            self.port,
            "POST",
            "/api/data-migration/import",
            body={"source_path": self.legacy_dir},
            headers={"Origin": same_origin, "X-Widget-Token": migrated_tok},
        )
        self.assertEqual(st_409, 409)
        self.assertEqual(json.loads(raw_409.decode("utf-8"))["code"], "target_already_configured")


class TestAdminDataMigrationUiNodeIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.node_bin = shutil.which("node")
        if not cls.node_bin:
            raise unittest.SkipTest("node binary is not available in PATH")

    def test_js_syntax_and_node_unit_tests(self):
        js_files = (
            os.path.join(REPO_ROOT, "shared", "api-token.js"),
            os.path.join(REPO_ROOT, "Admin", "js", "data-migration-core.js"),
            os.path.join(REPO_ROOT, "Admin", "js", "admin.js"),
            os.path.join(REPO_ROOT, "Admin", "test", "data-migration.test.js"),
        )
        for path in js_files:
            proc = subprocess.run(
                [self.node_bin, "--check", path],
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(
                proc.returncode,
                0,
                f"node --check failed for {path}:\n{proc.stdout}\n{proc.stderr}",
            )

        for test_path in (
            os.path.join(REPO_ROOT, "Admin", "test", "data-migration.test.js"),
            os.path.join(REPO_ROOT, "Admin", "test", "stream-prep.test.js"),
        ):
            proc_test = subprocess.run(
                [self.node_bin, "--test", test_path],
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(
                proc_test.returncode,
                0,
                f"node --test failed for {test_path}:\n{proc_test.stdout}\n{proc_test.stderr}",
            )

    def test_api_token_js_localhost_401_self_heal_and_lan_no_clear(self):
        script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');
const code = fs.readFileSync('shared/api-token.js', 'utf8');

(async () => {
  // 1. localhost: stale localStorage token gets 401 -> refreshes from /api/auth/token and retries once
  let stored = 'stale-old-token';
  const calls = [];
  const localCtx = {
    URL,
    location: {
      protocol: 'http:',
      hostname: 'localhost',
      origin: 'http://localhost:8080',
      href: 'http://localhost:8080/Admin/',
    },
    localStorage: {
      getItem: () => stored,
      setItem: (_k, v) => { stored = v; },
      removeItem: () => { stored = ''; },
    },
    fetch: async (url, opts) => {
      const hdrs = (opts && opts.headers) || {};
      calls.push({ url, tok: hdrs['X-Widget-Token'] || '' });
      if (url === '/api/auth/token') {
        return { ok: true, status: 200, json: async () => ({ api_token: 'fresh-new-token' }) };
      }
      if (hdrs['X-Widget-Token'] !== 'fresh-new-token') {
        return { ok: false, status: 401, json: async () => ({ error: 'unauthorized' }) };
      }
      return { ok: true, status: 200, json: async () => ({ status: 'imported' }) };
    },
  };
  localCtx.window = localCtx;
  vm.runInNewContext(code, localCtx);

  const res = await localCtx.window.authFetch('/api/data-migration/import', { method: 'POST' });
  assert.strictEqual(res.status, 200);
  assert.strictEqual(stored, 'fresh-new-token');
  assert.deepStrictEqual(calls, [
    { url: '/api/data-migration/import', tok: 'stale-old-token' },
    { url: '/api/auth/token', tok: '' },
    { url: '/api/data-migration/import', tok: 'fresh-new-token' },
  ]);

  // 2. LAN: 401 does NOT clear stored token or call /api/auth/token
  let lanStored = 'lan-user-token';
  const lanCalls = [];
  const lanCtx = {
    URL,
    location: {
      protocol: 'https:',
      hostname: '198.51.100.10',
      origin: 'https://198.51.100.10:8443',
      href: 'https://198.51.100.10:8443/Admin/',
    },
    localStorage: {
      getItem: () => lanStored,
      setItem: (_k, v) => { lanStored = v; },
      removeItem: () => { lanStored = ''; },
    },
    fetch: async (url, opts) => {
      const hdrs = (opts && opts.headers) || {};
      lanCalls.push({ url, tok: hdrs['X-Widget-Token'] || '' });
      return { ok: false, status: 401, json: async () => ({ error: 'unauthorized' }) };
    },
  };
  lanCtx.window = lanCtx;
  vm.runInNewContext(code, lanCtx);

  const lanRes = await lanCtx.window.authFetch('/api/config', {});
  assert.strictEqual(lanRes.status, 401);
  assert.strictEqual(lanStored, 'lan-user-token');
  assert.strictEqual(lanCalls.length, 1);
})().catch((e) => { console.error(e); process.exit(1); });
"""
        proc = subprocess.run(
            [self.node_bin, "-e", script],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(proc.returncode, 0, f"node failed:\n{proc.stdout}\n{proc.stderr}")

    def test_admin_ui_version_badge_auto_prompt_unselected_manual_preview_and_import_flow(self):
        script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const dmCoreCode = fs.readFileSync('Admin/js/data-migration-core.js', 'utf8');
const adminCode = fs.readFileSync('Admin/js/admin.js', 'utf8');

class FakeEl {
  constructor(tag, id = '') {
    this.tagName = String(tag || 'div').toUpperCase();
    this.id = id;
    this.className = '';
    this.textContent = '';
    this.value = '';
    this.type = '';
    this.name = '';
    this.title = '';
    this.checked = false;
    this.hidden = false;
    this.disabled = false;
    this.style = {};
    this.dataset = {};
    this.children = [];
    this._listeners = {};
    const clsSet = new Set();
    this.classList = {
      add: (c) => clsSet.add(c),
      remove: (c) => clsSet.delete(c),
      toggle: (c, f) => {
        const next = f === undefined ? !clsSet.has(c) : Boolean(f);
        if (next) clsSet.add(c); else clsSet.delete(c);
        return next;
      },
      contains: (c) => clsSet.has(c),
    };
  }
  get innerHTML() { return ''; }
  set innerHTML(v) { if (v === '') this.children = []; }
  appendChild(ch) { this.children.push(ch); return ch; }
  addEventListener(type, fn) {
    if (!this._listeners[type]) this._listeners[type] = [];
    this._listeners[type].push(fn);
  }
  click() {
    if (this.disabled) return;
    for (const fn of (this._listeners.click || [])) fn({ target: this, preventDefault() {} });
  }
  dispatch(type, ev = {}) {
    for (const fn of (this._listeners[type] || [])) fn({ target: this, preventDefault() {}, ...ev });
  }
  setAttribute(k, v) { this[k] = v; }
  scrollIntoView() {}
}

function findRadios(el, acc = []) {
  if (!el) return acc;
  if (el.tagName === 'INPUT' && el.type === 'radio') acc.push(el);
  for (const ch of (el.children || [])) findRadios(ch, acc);
  return acc;
}

function collectText(el) {
  if (!el) return '';
  let out = el.textContent || '';
  for (const ch of (el.children || [])) out += ' ' + collectText(ch);
  return out;
}

function flushMicrotasks() {
  return new Promise((r) => setTimeout(r, 15));
}

(async () => {
  const byId = {};
  const ensure = (id, tag = 'div') => {
    if (!byId[id]) byId[id] = new FakeEl(tag, id);
    return byId[id];
  };
  [
    'toast-banner', 'server-status-badge', 'app-version-badge', 'self-update-mode-badge',
    'btn-open-data-migration', 'config-error-banner', 'config-error-detail',
    'link-controller', 'btn-toggle-token', 'token-panel', 'api-token-input', 'btn-save-token',
    'data-migration-panel', 'btn-dm-refresh', 'btn-dm-close', 'dm-target-box', 'dm-target-path',
    'dm-cred-warning', 'dm-local-only-banner', 'dm-existing-data-banner',
    'dm-load-error', 'dm-load-error-detail', 'dm-candidates-list', 'dm-candidates-empty',
    'dm-manual-box', 'dm-manual-path-input', 'btn-dm-preview-manual', 'dm-manual-error',
    'dm-result-box', 'btn-dm-import', 'dm-import-hint',
    'common-system-card', 'btn-common-open-migration', 'common-app-version-text', 'common-self-update-note',
    'onboarding-guide', 'guide-clock-url', 'guide-ticker-url',
    'btn-guide-copy-clock', 'btn-guide-jump-clock', 'btn-guide-copy-ticker', 'btn-guide-open-ticker',
    'btn-guide-dismiss', 'btn-toggle-guide',
    'obs-global-status', 'obs-status-badge', 'obs-status-detail',
    'btn-obs-status-refresh', 'btn-obs-status-settings',
    'configured-count-badge', 'widget-cards-grid',
    'style-preset-buttons', 'style-fields-container', 'style-custom-css', 'style-css-count',
    'style-preview-stage', 'link-preview-open', 'btn-style-save', 'btn-style-reset',
    'ticker-text-input', 'ticker-speed-range', 'ticker-speed-label', 'btn-ticker-apply',
    'btn-ticker-add-preset', 'btn-ticker-save-presets', 'ticker-presets-list',
    'common-obs-card', 'common-obs-names-card', 'common-basic-card',
    'common-obs-port', 'common-obs-password', 'common-obs-pw-status',
    'common-obs-audio-desktop', 'common-obs-media-keyboard-bgm',
    'common-kb-bgm-fade-out-ms', 'common-kb-bgm-fade-in-ms',
    'common-streamer-name', 'common-channel-name', 'common-youtube-handle',
    'btn-common-obs-test', 'btn-common-obs-save', 'btn-common-obs-names-save', 'btn-common-save', 'common-obs-result',
    'ext-twitch-redirect-uri', 'ext-tc-redirect-uri', 'ext-yt-redirect-uri',
    'ext-twitch-channel', 'ext-twitch-client-id', 'ext-twitch-client-secret', 'ext-twitch-secret-status',
    'btn-ext-twitch-save', 'btn-ext-twitch-auth', 'btn-ext-twitch-test', 'ext-twitch-result',
    'ext-tc-client-id', 'ext-tc-client-secret', 'ext-tc-user-id', 'ext-tc-secret-status',
    'btn-ext-tc-save', 'btn-ext-tc-auth', 'btn-ext-tc-test', 'ext-tc-result',
    'ext-yt-client-id', 'ext-yt-client-secret', 'ext-yt-client-type', 'ext-yt-secret-status',
    'ext-yt-json-file', 'ext-yt-dropzone', 'ext-yt-file-name', 'btn-ext-yt-save-json',
    'btn-ext-yt-save-manual', 'btn-ext-yt-auth', 'btn-ext-yt-test', 'ext-yt-result',
    'ext-yt-port-note', 'ext-yt-port-warning', 'ext-yt-port-warning-detail', 'ext-yt-redirect-warning',
    'btn-ext-refresh-all', 'btn-copy-twitch-redirect', 'btn-copy-tc-redirect', 'btn-copy-yt-redirect',
  ].forEach((id) => ensure(id));
  byId['data-migration-panel'].hidden = true;
  byId['btn-dm-import'].disabled = true;

  let importedDone = false;
  let failCandidatesOnce = true;
  let refreshTokenCalled = 0;
  const importCalls = [];

  const fetchFn = async (url, opts = {}) => {
    if (url === '/api/config') {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          status: 'ok',
          app_version: '1.3.1',
          install_mode: 'dev',
          self_update_supported: false,
          self_update_disabled_reason: 'dev_git_worktree',
          config_status: { status: 'ok' },
          channel_name: importedDone ? 'imported_ch' : '',
          streamer_name: importedDone ? 'ImportedName' : '',
          obs_ws_port: 4455,
          wizard_completed: importedDone,
          configured_widgets: {},
        }),
      };
    }
    if (url.startsWith('/api/obs/status')) {
      return { ok: true, status: 200, json: async () => ({ ok: true, status: 'connected' }) };
    }
    if (url.startsWith('/api/youtube/live/status')) {
      return { ok: true, status: 200, json: async () => ({ client_secret_configured: false }) };
    }
    if (url === '/api/data-migration/candidates') {
      if (failCandidatesOnce) {
        failCandidatesOnce = false;
        return { ok: false, status: 503, json: async () => ({ error: 'temporary failure' }) };
      }
      return {
        ok: true,
        status: 200,
        json: async () => ({
          status: 'ok',
          local_only: false,
          can_import: !importedDone,
          target_data_dir: '/appdata/OBS_Widgets/data',
          target_has_existing_data: importedDone,
          migration_needed: !importedDone,
          auto_prompt: !importedDone,
          candidates: [
            {
              path: '/old/obs-widgets-v1.3.1/data',
              updated_at: '2026-12-25T10:00:00Z',
              updated_at_ts: 1766656800,
              already_migrated: importedDone,
              migrated_at: importedDone ? '2026-12-26T01:55:00Z' : '',
              config_corrupt: false,
              config_warning: '',
              has_credentials: true,
              summary: {
                has_twitch_config: true,
                has_credentials: true,
                pngtuber_image_count: 2,
                has_stream_prep: true,
                has_youtube_integration: false,
                has_tls_certs: true,
                log_file_count: 1,
              },
            },
          ],
        }),
      };
    }
    if (url === '/api/data-migration/preview') {
      const body = JSON.parse(opts.body || '{}');
      return {
        ok: true,
        status: 200,
        json: async () => ({
          status: 'ok',
          can_import: true,
          target_has_existing_data: false,
          candidate: {
            path: body.path,
            updated_at: '2026-12-25T11:00:00Z',
            updated_at_ts: 1766660400,
            already_migrated: false,
            migrated_at: '',
            config_corrupt: false,
            config_warning: '',
            has_credentials: true,
            summary: { has_twitch_config: true, has_credentials: true, pngtuber_image_count: 0, log_file_count: 0 },
          },
        }),
      };
    }
    if (url === '/api/data-migration/import') {
      const body = JSON.parse(opts.body || '{}');
      importCalls.push(body.source_path);
      importedDone = true;
      return {
        ok: true,
        status: 200,
        json: async () => ({
          status: 'imported',
          source_path: body.source_path,
          copied_file_count: 8,
          migrated_at: '2026-12-26T01:55:00Z',
          tls_certs_imported: true,
        }),
      };
    }
    return { ok: true, status: 200, json: async () => ({}) };
  };

  const document = {
    hidden: false,
    activeElement: null,
    body: new FakeEl('body'),
    createElement: (tag) => new FakeEl(tag),
    createTextNode: (t) => ({ tagName: '#text', textContent: t, children: [] }),
    getElementById: (id) => byId[id] || null,
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener: () => {},
    execCommand: () => true,
  };
  const ctx = {
    console,
    URL,
    setTimeout,
    clearTimeout,
    BroadcastChannel: class { postMessage() {} close() {} },
    navigator: {},
    localStorage: { getItem: () => null, setItem: () => {}, removeItem: () => {} },
    fetch: fetchFn,
    authFetch: fetchFn,
    refreshWidgetApiToken: async () => { refreshTokenCalled += 1; return 'new-tok'; },
    setWidgetApiToken: () => {},
    addEventListener: () => {},
    open: () => {},
    location: { origin: 'http://localhost:8080', hostname: 'localhost', port: '8080', hash: '' },
    document,
  };
  ctx.window = ctx;
  ctx.globalThis = ctx;

  vm.runInNewContext(dmCoreCode, ctx);
  vm.runInNewContext(adminCode, ctx);
  await flushMicrotasks();

  // 1. ヘッダーにバージョンと開発環境自己更新無効バッジが表示されること
  assert.strictEqual(byId['app-version-badge'].hidden, false);
  assert.strictEqual(byId['app-version-badge'].textContent, 'v1.3.1');
  assert.strictEqual(byId['self-update-mode-badge'].hidden, false);
  assert.strictEqual(byId['self-update-mode-badge'].textContent, '開発環境: 自己更新無効');

  // 2. ST-1: 初回 candidates 取得失敗時に固着せず、開いて再確認で正常復帰すること
  assert.strictEqual(byId['dm-load-error'].hidden, false);
  assert.strictEqual(byId['btn-dm-refresh'].disabled, false);
  byId['btn-dm-refresh'].click();
  await flushMicrotasks();

  assert.strictEqual(byId['dm-load-error'].hidden, true);
  assert.strictEqual(byId['data-migration-panel'].hidden, false);
  // 無言自動取り込み禁止・デフォルト未選択
  assert.strictEqual(importCalls.length, 0);
  assert.strictEqual(byId['btn-dm-import'].disabled, true);
  let radios = findRadios(byId['dm-candidates-list']);
  assert.strictEqual(radios.length, 1);
  assert.strictEqual(radios[0].checked, false);

  // 3. 手動パスプレビュー -> 候補追加 (この時点でもデフォルト未選択)
  byId['dm-manual-path-input'].value = '/manual/drive_d/data';
  byId['btn-dm-preview-manual'].click();
  await flushMicrotasks();
  radios = findRadios(byId['dm-candidates-list']);
  assert.strictEqual(radios.length, 2);
  assert.strictEqual(radios[0].value, '/manual/drive_d/data');
  assert.strictEqual(radios[0].checked, false);
  assert.strictEqual(byId['btn-dm-import'].disabled, true);

  // 4. 明示選択 -> 承認取り込み -> トークン更新 -> /api/config 再同期 -> 409 上書き防止状態へ遷移
  radios[0].checked = true;
  radios[0].dispatch('change');
  assert.strictEqual(byId['btn-dm-import'].disabled, false);

  byId['btn-dm-import'].click();
  await flushMicrotasks();

  assert.deepStrictEqual(importCalls, ['/manual/drive_d/data']);
  assert.strictEqual(refreshTokenCalled, 1);
  assert.strictEqual(byId['common-channel-name'].value, 'imported_ch');
  assert.strictEqual(byId['dm-existing-data-banner'].hidden, false);
  assert.strictEqual(byId['btn-dm-import'].disabled, true);
  assert.ok(collectText(byId['dm-result-box']).includes('TLS 証明書を取り込みました'));
})().catch((e) => { console.error(e); process.exit(1); });
"""
        proc = subprocess.run(
            [self.node_bin, "-e", script],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(proc.returncode, 0, f"node failed:\n{proc.stdout}\n{proc.stderr}")


if __name__ == "__main__":
    unittest.main(verbosity=2)

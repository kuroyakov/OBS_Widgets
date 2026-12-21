#!/usr/bin/env python3
"""
Issue #187: お知らせバー編集の公開側対応（シーン連動設定・プリセット割り当て明示化）テスト
- server/config.py: validate_ticker_scene_map / validate_public_obs_scene_names_unique /
  save_twitch_config の obs_scene_names キー単位マージ・重複拒否・Private Controller 4件互換クランプ /
  破損 ticker_scene_map 読込サニタイズ (T4) / detect_configured_widgets 本番経路 (T7)
- server/handler.py: GET /api/config の ticker_scene_map 認証境界・POST /api/twitch/save-config 400/409 副作用なし
- Ticker/js/info.js: env.configReady / env-config.local.js 明示キー優先 / 照合順序 (starting -> live[0..N-1] ->
  intermission -> ending) / Live 3〜5・Intermission / 縮小後不発火 / 手動重複先勝ち / T1 巻き戻し防止 / T2 保全 / T5 再接続
- Admin/js/admin.js: Starting 1 + Live 1〜5 追加・削除・↑↓並び替えペア移動 + Intermission 1 + Ending 1 /
  プリセット削除時の全スロット再計算 / 重複シーン名ブロック / OBS 未接続・空・未検出・世代競合 (T1/T2)
"""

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

from server import config as server_config  # noqa: E402
from server import handler as server_handler  # noqa: E402


def _http_request(port, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    hdrs = dict(headers or {})
    raw_body = None
    if body is not None:
        raw_body = json.dumps(body).encode("utf-8") if isinstance(body, (dict, list)) else body
        hdrs.setdefault("Content-Type", "application/json")
        hdrs["Content-Length"] = str(len(raw_body))
    try:
        conn.request(method, path, body=raw_body, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        resp.close()
        return resp.status, resp_headers, data
    finally:
        conn.close()


class _TickerSceneServerBase(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_config_file = server_config.CONFIG_FILE
        self._orig_env_local = server_config.ENV_LOCAL_JS_FILE
        self._orig_cache = dict(server_config._CONFIG_CACHE)
        self._orig_env_names_cache = dict(server_config._ENV_LOCAL_NAMES_CACHE)

        self.cfg_path = os.path.join(self._tmpdir.name, "twitch_config.json")
        self.env_local_path = os.path.join(self._tmpdir.name, "missing-env.local.js")
        server_config.CONFIG_FILE = self.cfg_path
        server_config.ENV_LOCAL_JS_FILE = self.env_local_path
        server_config._CONFIG_CACHE["key"] = None
        server_config._CONFIG_CACHE["value"] = None
        server_config._CONFIG_CACHE["status"] = None
        server_config._ENV_LOCAL_NAMES_CACHE["key"] = None
        server_config._ENV_LOCAL_NAMES_CACHE["value"] = None

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), server_handler.UnifiedWidgetHandler)
        self.port = self.server.server_address[1]
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self._thread.join(timeout=3)
        server_config.CONFIG_FILE = self._orig_config_file
        server_config.ENV_LOCAL_JS_FILE = self._orig_env_local
        server_config._CONFIG_CACHE.clear()
        server_config._CONFIG_CACHE.update(self._orig_cache)
        server_config._ENV_LOCAL_NAMES_CACHE.clear()
        server_config._ENV_LOCAL_NAMES_CACHE.update(self._orig_env_names_cache)
        self._tmpdir.cleanup()

    def _write_cfg(self, data):
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        server_config._CONFIG_CACHE["key"] = None
        server_config._CONFIG_CACHE["value"] = None
        server_config._CONFIG_CACHE["status"] = None

    def _read_cfg_raw(self):
        with open(self.cfg_path, "r", encoding="utf-8") as f:
            return f.read()


class TestTickerSceneMapValidationUnit(unittest.TestCase):
    def test_validate_ticker_scene_map_default_args_and_boundaries(self):
        # 本番デフォルト引数 (preset_count=None -> MAX_TICKER_PRESETS=20)
        self.assertIsNone(server_config.validate_ticker_scene_map(None))
        valid_1 = server_config.validate_ticker_scene_map(
            {"starting": 0, "live": [1], "intermission": None, "ending": 19}
        )
        self.assertEqual(
            valid_1,
            {"starting": 0, "live": [1], "intermission": None, "ending": 19},
        )
        valid_5 = server_config.validate_ticker_scene_map(
            {"starting": None, "live": [0, 1, 2, 3, 4], "intermission": 2, "ending": None},
            preset_count=5,
        )
        self.assertEqual(len(valid_5["live"]), 5)

        invalid_cases = [
            "not-a-dict",
            123,
            True,
            [],
            {},  # missing live
            {"starting": 0, "live": []},  # live len 0
            {"starting": 0, "live": [0, 1, 2, 3, 4, 5]},  # live len 6
            {"starting": 0, "live": "not-list"},
            {"starting": True, "live": [0]},
            {"starting": False, "live": [0]},
            {"intermission": True, "live": [0]},
            {"ending": False, "live": [0]},
            {"starting": 0, "live": [True]},
            {"starting": 0, "live": [False]},
            {"starting": -1, "live": [0]},
            {"starting": 0, "live": [-1]},
            {"starting": 20, "live": [0]},
            {"starting": 0, "live": [20]},
            {"starting": 1.5, "live": [0]},
            {"starting": "0", "live": [0]},
            {"starting": 0, "live": [0], "verticalMain": 0},  # unknown key
        ]
        for bad in invalid_cases:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    server_config.validate_ticker_scene_map(bad)

        # preset_count 境界
        with self.assertRaises(ValueError):
            server_config.validate_ticker_scene_map({"live": [4]}, preset_count=4)
        with self.assertRaises(ValueError):
            server_config.validate_ticker_scene_map({"intermission": 2, "live": [0]}, preset_count=2)

    def test_detect_configured_widgets_counts_ticker_scene_map_without_writing(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = {"ticker_scene_map": {"starting": 0, "live": [1], "intermission": None, "ending": None}}
            res = server_config.detect_configured_widgets(cfg, data_dir=tmp, base_dir=tmp)
            self.assertTrue(res["ticker"])
            self.assertEqual(os.listdir(tmp), [])


class TestTickerSceneConfigApi(_TickerSceneServerBase):
    def test_obs_scene_names_key_merge_preserves_private_and_other_keys_and_clears_shrunk_live(self):
        self._write_cfg(
            {
                "api_token": "tok",
                "obs_scene_names": {
                    "starting": "旧開始",
                    "liveMain": "旧メイン",
                    "liveChat": "旧雑談",
                    "live3": "旧Live3",
                    "intermission": "旧中断",
                    "ending": "旧終了",
                    "verticalMain": "縦メイン",
                    "verticalChat": "縦雑談",
                    "customPrivateKey": "保持される値",
                },
                "obs_media_sources": {"bgm": "BGM1", "intro": "Intro1"},
            }
        )

        # 公開 8 キーを保存（Live を 1 件へ縮小 → liveChat / live3..5 を "" で明示クリア）
        payload = {
            "ticker_presets": [
                {"label": "開始", "msg": "開始メッセージ"},
                {"label": "本番", "msg": "本番メッセージ"},
                {"label": "中断", "msg": "中断メッセージ"},
                {"label": "終了", "msg": "終了メッセージ"},
            ],
            "obs_scene_names": {
                "starting": "新開始",
                "liveMain": "新メイン",
                "liveChat": "",
                "live3": "",
                "live4": "",
                "live5": "",
                "intermission": "新中断",
                "ending": "新終了",
            },
            "ticker_scene_map": {
                "starting": 0,
                "live": [1],
                "intermission": 2,
                "ending": 3,
            },
        }
        with mock.patch.object(server_handler, "validate_twitch_token", return_value={"valid": False}):
            st, _, _ = _http_request(self.port, "POST", "/api/twitch/save-config", body=payload)
        self.assertEqual(st, 200)

        saved = json.loads(self._read_cfg_raw())
        self.assertEqual(saved["obs_scene_names"]["starting"], "新開始")
        self.assertEqual(saved["obs_scene_names"]["liveMain"], "新メイン")
        self.assertEqual(saved["obs_scene_names"]["liveChat"], "")
        self.assertEqual(saved["obs_scene_names"]["live3"], "")
        self.assertEqual(saved["obs_scene_names"]["intermission"], "新中断")
        self.assertEqual(saved["obs_scene_names"]["ending"], "新終了")
        # Private 側・その他キーは一切消失しない
        self.assertEqual(saved["obs_scene_names"]["verticalMain"], "縦メイン")
        self.assertEqual(saved["obs_scene_names"]["verticalChat"], "縦雑談")
        self.assertEqual(saved["obs_scene_names"]["customPrivateKey"], "保持される値")
        self.assertEqual(
            saved["ticker_scene_map"],
            {"starting": 0, "live": [1], "intermission": 2, "ending": 3},
        )

        # Issue #199: obs_media_sources 等もキー単位マージで既存固有キーを保全する
        with mock.patch.object(server_handler, "validate_twitch_token", return_value={"valid": False}):
            st2, _, _ = _http_request(
                self.port,
                "POST",
                "/api/twitch/save-config",
                body={"obs_media_sources": {"bgm": "BGM2"}},
            )
        self.assertEqual(st2, 200)
        saved2 = json.loads(self._read_cfg_raw())
        self.assertEqual(saved2["obs_media_sources"], {"bgm": "BGM2", "intro": "Intro1"})

    def test_obs_name_maps_key_merge_preserves_private_keys_and_allows_empty_and_duplicates(self):
        self._write_cfg(
            {
                "api_token": "tok",
                "obs_media_sources": {
                    "bgm": "OldBGM",
                    "intro": "IntroVideo",
                    "outro": "OutroVideo",
                },
                "obs_filter_names": {
                    "bgmFadeIn": "OldIn",
                    "bgmFadeOut": "OldOut",
                    "introMove": "IntroMove",
                    "splatoonResultBlur": "ResultBlur",
                },
                "obs_audio_sources": {
                    "desktop": "OldDesktop",
                    "keyboardVisualizer": "KeyboardSrc",
                    "pngtuber": "PngTuberSrc",
                },
            }
        )
        with mock.patch.object(server_handler, "validate_twitch_token", return_value={"valid": False}):
            st, _, _ = _http_request(
                self.port,
                "POST",
                "/api/twitch/save-config",
                body={
                    "obs_media_sources": {"bgm": "NewBGM"},
                    "obs_filter_names": {"bgmFadeIn": "SameFilter", "bgmFadeOut": "SameFilter"},
                    "obs_audio_sources": {"desktop": ""},
                },
            )
        self.assertEqual(st, 200)
        saved = json.loads(self._read_cfg_raw())
        # 部分保存で未指定キー（Private 固有キー）が保持される
        self.assertEqual(
            saved["obs_media_sources"],
            {"bgm": "NewBGM", "intro": "IntroVideo", "outro": "OutroVideo"},
        )
        # 重複値は obs_scene_names 以外では許可される
        self.assertEqual(
            saved["obs_filter_names"],
            {
                "bgmFadeIn": "SameFilter",
                "bgmFadeOut": "SameFilter",
                "introMove": "IntroMove",
                "splatoonResultBlur": "ResultBlur",
            },
        )
        # 空文字上書きが保持され、他キーも消えない
        self.assertEqual(
            saved["obs_audio_sources"],
            {
                "desktop": "",
                "keyboardVisualizer": "KeyboardSrc",
                "pngtuber": "PngTuberSrc",
            },
        )

        # 空文字へのクリア（bgm）でも他キー保全
        with mock.patch.object(server_handler, "validate_twitch_token", return_value={"valid": False}):
            st2, _, _ = _http_request(
                self.port,
                "POST",
                "/api/twitch/save-config",
                body={"obs_media_sources": {"bgm": ""}},
            )
        self.assertEqual(st2, 200)
        saved2 = json.loads(self._read_cfg_raw())
        self.assertEqual(
            saved2["obs_media_sources"],
            {"bgm": "", "intro": "IntroVideo", "outro": "OutroVideo"},
        )

    def test_obs_name_maps_merged_entry_limit_64_rejected_400_with_no_side_effects(self):
        limit = server_config.MAX_OBS_NAME_MAP_ENTRIES
        for field in (
            "obs_scene_names",
            "obs_media_sources",
            "obs_filter_names",
            "obs_audio_sources",
        ):
            with self.subTest(field=field):
                existing = {f"existing_{i}": f"Val{i}" for i in range(limit)}
                self._write_cfg({"api_token": "tok", field: existing})
                before_raw = self._read_cfg_raw()
                st, _, body = _http_request(
                    self.port,
                    "POST",
                    "/api/twitch/save-config",
                    body={field: {"overflow_key": "OverflowVal"}},
                )
                self.assertEqual(st, 400, f"{field}: expected 400, got {st} ({body})")
                self.assertEqual(self._read_cfg_raw(), before_raw)

    def test_duplicate_public_scene_names_rejected_with_no_side_effects_but_vertical_and_empty_allowed(self):
        self._write_cfg(
            {
                "api_token": "tok",
                "obs_scene_names": {
                    "starting": "StartScene",
                    "liveMain": "MainScene",
                    "verticalMain": "MainScene",  # 非公開キーとは重複判定しない
                },
            }
        )
        before_raw = self._read_cfg_raw()

        # 公開 8 キー同士の重複（新規リクエスト内・既存マージ後・空白トリム含む）はすべて 400 かつ副作用なし
        dup_payloads = [
            {"obs_scene_names": {"starting": "Dup", "liveMain": "Dup"}},
            {"obs_scene_names": {"liveMain": "Dup", "live3": "  Dup  "}},
            {"obs_scene_names": {"intermission": "Same", "ending": "Same"}},
            {"obs_scene_names": {"live4": "StartScene"}},  # 既存 starting と衝突
        ]
        for bad in dup_payloads:
            with self.subTest(bad=bad):
                st, _, _ = _http_request(self.port, "POST", "/api/twitch/save-config", body=bad)
                self.assertEqual(st, 400)
                self.assertEqual(self._read_cfg_raw(), before_raw)

        # 空文字同士の重複・非公開キー verticalMain と同名・同一プリセット複数割り当ては 200 許可
        ok_payload = {
            "obs_scene_names": {
                "starting": "StartScene",
                "liveMain": "MainScene",  # verticalMain と同名だが許可
                "liveChat": "",
                "live3": "",
                "live4": "",
                "live5": "",
                "intermission": "",
                "ending": "EndScene",
            },
            "ticker_scene_map": {
                "starting": 1,
                "live": [1, 1],
                "intermission": 1,
                "ending": 1,
            },
        }
        with mock.patch.object(server_handler, "validate_twitch_token", return_value={"valid": False}):
            st_ok, _, _ = _http_request(self.port, "POST", "/api/twitch/save-config", body=ok_payload)
        self.assertEqual(st_ok, 200)

    def test_invalid_ticker_scene_map_rejected_400_with_no_side_effects(self):
        self._write_cfg(
            {
                "api_token": "tok",
                "ticker_presets": [
                    {"label": "P1", "msg": "M1"},
                    {"label": "P2", "msg": "M2"},
                ],
            }
        )
        before_raw = self._read_cfg_raw()

        invalid_payloads = [
            {"ticker_scene_map": {"starting": 0, "live": []}},
            {"ticker_scene_map": {"starting": 0, "live": [0, 0, 0, 0, 0, 0]}},
            {"ticker_scene_map": {"starting": 0, "live": "bad"}},
            {"ticker_scene_map": {"starting": True, "live": [0]}},
            {"ticker_scene_map": {"intermission": False, "live": [0]}},
            {"ticker_scene_map": {"starting": 0, "live": [True]}},
            {"ticker_scene_map": {"starting": 2, "live": [0]}},  # 既存プリセット2件に対して範囲外
            {"ticker_scene_map": {"starting": 0, "live": [0], "intermission": 2}},
            {"ticker_scene_map": {"starting": 0, "live": [0], "unknown": 0}},
            {
                "ticker_presets": [{"label": "OnlyOne", "msg": "One"}],
                "ticker_scene_map": {"starting": 0, "live": [1]},  # 同一リクエストの件数1に対して範囲外
            },
        ]
        for bad in invalid_payloads:
            with self.subTest(bad=bad):
                st, _, _ = _http_request(self.port, "POST", "/api/twitch/save-config", body=bad)
                self.assertEqual(st, 400)
                self.assertEqual(self._read_cfg_raw(), before_raw)

    def test_private_controller_presets_only_save_clamps_out_of_range_scene_map(self):
        self._write_cfg(
            {
                "api_token": "tok",
                "ticker_presets": [{"label": f"P{i}", "msg": f"M{i}"} for i in range(6)],
                "ticker_scene_map": {
                    "starting": 0,
                    "live": [1, 4, 5],
                    "intermission": 5,
                    "ending": 3,
                },
            }
        )
        # Private Controller の先頭 4 件単独保存（ticker_scene_map なし）で 400 にならない
        four_presets = [{"label": f"C{i}", "msg": f"CM{i}"} for i in range(4)]
        with mock.patch.object(server_handler, "validate_twitch_token", return_value={"valid": False}):
            st, _, _ = _http_request(
                self.port,
                "POST",
                "/api/twitch/save-config",
                body={"ticker_presets": four_presets},
            )
        self.assertEqual(st, 200)
        saved = json.loads(self._read_cfg_raw())
        self.assertEqual(len(saved["ticker_presets"]), 4)
        self.assertEqual(
            saved["ticker_scene_map"],
            {
                "starting": 0,
                "live": [1, None, None],
                "intermission": None,
                "ending": 3,
            },
        )

    def test_corrupt_config_returns_409_without_modifying_file(self):
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            f.write("{broken json")
        server_config._CONFIG_CACHE["key"] = None
        server_config._CONFIG_CACHE["value"] = None
        server_config._CONFIG_CACHE["status"] = None

        st, _, _ = _http_request(
            self.port,
            "POST",
            "/api/twitch/save-config",
            body={"ticker_scene_map": {"starting": 0, "live": [1], "intermission": None, "ending": None}},
        )
        self.assertEqual(st, 409)
        self.assertEqual(self._read_cfg_raw(), "{broken json")

    def test_corrupt_ticker_scene_map_on_load_is_sanitized_without_crashing(self):
        # 1. 不正な要素・長さ超過・bool・範囲外は要素単位で安全補正し stderr へ警告出力 (T4)
        self._write_cfg(
            {
                "api_token": "tok",
                "ticker_presets": [{"label": "A", "msg": "MA"}, {"label": "B", "msg": "MB"}],
                "ticker_scene_map": {
                    "starting": True,
                    "live": [0, 1, 99, False, -1, 0],
                    "intermission": "bad",
                    "ending": 1,
                    "extraKey": 0,
                },
            }
        )
        stderr_buf = io.StringIO()
        with mock.patch.object(sys, "stderr", stderr_buf):
            st, _, raw = _http_request(self.port, "GET", "/api/config")
        self.assertEqual(st, 200)
        body = json.loads(raw.decode("utf-8"))
        self.assertEqual(
            body["ticker_scene_map"],
            {
                "starting": None,
                "live": [0, 1, None, None, None],
                "intermission": None,
                "ending": 1,
            },
        )
        self.assertIn("ticker_scene_map", stderr_buf.getvalue())

        # 2. live が空配列 -> 有効範囲の [1, 1] へフォールバック (preset_count=2 なので 1 は有効)
        self._write_cfg(
            {
                "api_token": "tok",
                "ticker_presets": [{"label": "A", "msg": "MA"}, {"label": "B", "msg": "MB"}],
                "ticker_scene_map": {"starting": 0, "live": []},
            }
        )
        stderr_buf2 = io.StringIO()
        with mock.patch.object(sys, "stderr", stderr_buf2):
            st2, _, raw2 = _http_request(self.port, "GET", "/api/config")
        self.assertEqual(st2, 200)
        body2 = json.loads(raw2.decode("utf-8"))
        self.assertEqual(body2["ticker_scene_map"]["live"], [1, 1])

        # 3. 非 dict -> None として無視しサーバーを落とさない
        self._write_cfg({"api_token": "tok", "ticker_scene_map": ["corrupt"]})
        stderr_buf3 = io.StringIO()
        with mock.patch.object(sys, "stderr", stderr_buf3):
            st3, _, raw3 = _http_request(self.port, "GET", "/api/config")
        self.assertEqual(st3, 200)
        body3 = json.loads(raw3.decode("utf-8"))
        self.assertIsNone(body3["ticker_scene_map"])

    def test_api_config_auth_boundary_for_ticker_scene_map_and_no_auto_write(self):
        self._write_cfg(
            {
                "api_token": "secret-tok",
                "obs_scene_names": {"starting": "開始"},
                "ticker_scene_map": {"starting": 0, "live": [1, 1], "intermission": None, "ending": 3},
            }
        )
        # localhost: 返却される
        st, _, raw = _http_request(self.port, "GET", "/api/config")
        self.assertEqual(st, 200)
        body = json.loads(raw.decode("utf-8"))
        self.assertEqual(body["ticker_scene_map"]["live"], [1, 1])

        # Origin: null: 非返却
        st_null, _, raw_null = _http_request(self.port, "GET", "/api/config", headers={"Origin": "null"})
        self.assertEqual(st_null, 200)
        self.assertNotIn("ticker_scene_map", json.loads(raw_null.decode("utf-8")))

        # LAN 未認証 / 不正トークン: 非返却、有効トークン: 返却
        with mock.patch.object(server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False):
            st_lan, _, raw_lan = _http_request(self.port, "GET", "/api/config")
            self.assertEqual(st_lan, 200)
            self.assertNotIn("ticker_scene_map", json.loads(raw_lan.decode("utf-8")))

            st_bad, _, raw_bad = _http_request(
                self.port, "GET", "/api/config", headers={"X-Widget-Token": "wrong"}
            )
            self.assertEqual(st_bad, 200)
            self.assertNotIn("ticker_scene_map", json.loads(raw_bad.decode("utf-8")))

            st_ok, _, raw_ok = _http_request(
                self.port, "GET", "/api/config", headers={"X-Widget-Token": "secret-tok"}
            )
            self.assertEqual(st_ok, 200)
            self.assertEqual(json.loads(raw_ok.decode("utf-8"))["ticker_scene_map"]["starting"], 0)

        # 未設定ファイル読込で自動書き換えしない (T4)
        self._write_cfg({"api_token": "secret-tok"})
        before_unset = self._read_cfg_raw()
        st_unset, _, raw_unset = _http_request(self.port, "GET", "/api/config")
        self.assertEqual(st_unset, 200)
        self.assertIsNone(json.loads(raw_unset.decode("utf-8"))["ticker_scene_map"])
        self.assertEqual(self._read_cfg_raw(), before_unset)


class TestTickerAndAdminJsLogic(unittest.TestCase):
    def _require_node(self):
        node_bin = shutil.which("node")
        if not node_bin:
            self.fail("node runtime is required to verify JS logic")
        return node_bin

    def test_js_syntax_check_with_timeout(self):
        node_bin = self._require_node()
        for rel in ("Ticker/js/info.js", "Admin/js/admin.js", "shared/env-config.js"):
            proc = subprocess.run(
                [node_bin, "--check", os.path.join(REPO_ROOT, rel)],
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(proc.returncode, 0, f"syntax check failed for {rel}: {proc.stderr}")

    def test_admin_html_contains_ticker_scene_elements_and_compat_note(self):
        with open(os.path.join(REPO_ROOT, "Admin", "index.html"), "r", encoding="utf-8") as f:
            html = f.read()
        for el_id in (
            "ticker-scene-card",
            "btn-ticker-fetch-scenes",
            "btn-ticker-save-scene-map",
            "btn-ticker-add-live",
            "ticker-obs-scenes-badge",
            "ticker-obs-scenes-detail",
            "ticker-scene-dup-warning",
            "ticker-scene-slots",
            "ticker-scene-slot-starting",
            "ticker-scene-slots-live",
            "ticker-scene-slot-intermission",
            "ticker-scene-slot-ending",
        ):
            self.assertIn(f'id="{el_id}"', html)
        self.assertIn("Live 1", html)
        self.assertIn("Live 2", html)
        self.assertIn("Private", html)
        self.assertNotIn("verticalMain", html)
        self.assertNotIn("verticalChat", html)

    def test_ticker_info_js_dynamic_sync_priority_order_and_race_guards(self):
        node_bin = self._require_node()
        script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');
const code = fs.readFileSync('Ticker/js/info.js', 'utf8');

function createTickerHarness(opts = {}) {
  const storage = new Map(Object.entries(opts.initialStorage || {}));
  const localStorage = {
    getItem: (k) => (storage.has(k) ? storage.get(k) : null),
    setItem: (k, v) => { storage.set(k, String(v)); },
  };
  function makeEl(id) {
    return {
      id,
      style: {},
      textContent: '',
      offsetWidth: 400,
      offsetHeight: 56,
      children: [],
      set innerHTML(v) { if (v === '') { this.children = []; this.textContent = ''; } },
      get innerHTML() { return this.textContent; },
      appendChild(ch) {
        this.children.push(ch);
        this.textContent += (ch.textContent || ch.data || '');
        return ch;
      },
      cloneNode() {
        return {
          removeAttribute() {},
          setAttribute() {},
          remove() {},
        };
      },
    };
  }
  const track = makeEl('ticker-track');
  const item = makeEl('ticker-item');
  const doc = {
    getElementById: (id) => (id === 'ticker-track' ? track : item),
    createTextNode: (t) => ({ data: t, textContent: t }),
    createElement: () => makeEl('span'),
    fonts: { ready: Promise.resolve() },
  };

  let obsListeners = {};
  let onConnectedFn = null;
  const obsMock = {
    on: (ev, fn) => { obsListeners[ev] = fn; },
    call: async (method) => {
      if (method === 'GetCurrentProgramScene') {
        if (typeof opts.getCurrentSceneImpl === 'function') {
          return opts.getCurrentSceneImpl();
        }
        return { currentProgramSceneName: opts.initialObsScene || 'Starting' };
      }
      return {};
    },
  };

  let syncFn = null;
  let configReadyResolve = null;
  const configReady = new Promise((r) => { configReadyResolve = r; });

  const envObj = {
    OBS_FALLBACK_ADDRESSES: ['ws://127.0.0.1:4455'],
    OBS_DEFAULT_PASSWORD: '',
    OBS_SCENE_NAMES: Object.assign(
      { starting: 'Starting', liveMain: 'Live Main', liveChat: 'Live Chat', ending: 'Ending', intermission: '' },
      opts.localSceneNames || {}
    ),
    configReady,
  };

  const sandbox = {
    console,
    Promise,
    localStorage,
    document: doc,
    fetch: opts.fetchImpl,
    authFetch: opts.authFetchImpl,
    setInterval: (fn) => { syncFn = fn; return 1; },
    setTimeout: () => 2,
    clearTimeout: () => {},
    BroadcastChannel: class { constructor() {} close() {} },
    addEventListener: () => {},
    OBSWidgetsEnv: envObj,
    OBSWidgetsHubClient: {
      createObsHubClient: (cfg) => {
        obsListeners.CurrentProgramSceneChanged = (d) => cfg.onSceneChanged({ scene_name: d && d.sceneName });
        onConnectedFn = () => cfg.onSnapshot({ ok: true, state: 'connected', current_program_scene: 'Starting' });
        return { connect() {}, disconnect() {} };
      },
    },
    OBSWidgetsClient: {
      createManagedObsClient: (cfg) => {
        cfg.setupListeners(obsMock);
        onConnectedFn = () => cfg.onConnected(obsMock);
        return { connect() {} };
      },
    },
  };
  if (opts.localSceneNames) {
    sandbox.OBS_LOCAL_ENV = { OBS_SCENE_NAMES: opts.localSceneNames };
  }
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;

  vm.runInNewContext(code, sandbox, { filename: 'Ticker/js/info.js' });

  return {
    storage,
    item,
    resolveConfigReady: (data) => configReadyResolve(data),
    triggerScene: (sceneName) => obsListeners.CurrentProgramSceneChanged({ sceneName }),
    triggerOnConnected: () => onConnectedFn(),
    runSync: () => syncFn(),
  };
}

(async () => {
  // 1. configReady 後の動的反映 + env-config.local.js 明示キー優先 + Live 3〜5 / Intermission / 縮小後不発火
  const savedPosts = [];
  let configPayload = {
    obs_scene_names: {
      starting: 'ServerStart_IgnoredByLocal',
      liveMain: 'GameScene',
      liveChat: 'ChatScene',
      live3: 'MusicScene',
      live4: 'ArtScene',
      live5: 'SpecialScene',
      intermission: 'BreakScene',
      ending: 'EndScene',
    },
    ticker_presets: [
      { label: '開始', msg: '開始です' },
      { label: 'ゲーム', msg: 'ゲーム中' },
      { label: '音楽', msg: '演奏中' },
      { label: '中断', msg: '休憩中です' },
      { label: '終了', msg: 'お疲れ様でした' },
    ],
    ticker_scene_map: {
      starting: 0,
      live: [1, 1, 2, null, 2],
      intermission: 3,
      ending: 4,
    },
    current_ticker: '',
    ticker_speed: 80,
  };
  let authFetchUsed = 0;
  const h1 = createTickerHarness({
    localSceneNames: { starting: 'LocalStartPriority' },
    authFetchImpl: async (url, init) => {
      authFetchUsed += 1;
      if (url === '/api/twitch/save-config') {
        savedPosts.push(JSON.parse(init.body));
        return { ok: true, status: 200, json: async () => ({ status: 'saved' }) };
      }
      return { ok: true, status: 200, json: async () => configPayload };
    },
    fetchImpl: async () => { throw new Error('raw fetch should not be called when authFetch exists'); },
  });

  h1.resolveConfigReady(configPayload);
  await new Promise((r) => setTimeout(r, 10));

  // localEnv 明示キー (starting) がサーバー値より優先される
  h1.triggerScene('ServerStart_IgnoredByLocal');
  assert.strictEqual(savedPosts.length, 0, 'server starting scene must be overridden by localEnv');
  h1.triggerScene('LocalStartPriority');
  assert.strictEqual(savedPosts.length, 1);
  assert.strictEqual(savedPosts[0].current_ticker, '開始です');

  // Live 3 / Live 4 (null=変更しない) / Live 5 / Intermission / Ending
  h1.triggerScene('MusicScene');
  assert.strictEqual(savedPosts[savedPosts.length - 1].current_ticker, '演奏中');
  const countBeforeNull = savedPosts.length;
  h1.triggerScene('ArtScene');
  assert.strictEqual(savedPosts.length, countBeforeNull, 'null preset slot must keep current display');
  h1.triggerScene('BreakScene');
  assert.strictEqual(savedPosts[savedPosts.length - 1].current_ticker, '休憩中です');
  h1.triggerScene('EndScene');
  assert.strictEqual(savedPosts[savedPosts.length - 1].current_ticker, 'お疲れ様でした');

  // 動的同期 (リロード不要) で Live を 1 件へ縮小 → 旧 ChatScene / MusicScene は発火しない
  configPayload = {
    obs_scene_names: {
      starting: 'ServerStart_StillIgnored',
      liveMain: 'OnlyMain',
      liveChat: '',
      live3: '',
      live4: '',
      live5: '',
      intermission: '',
      ending: 'EndScene',
    },
    ticker_presets: [
      { label: '開始', msg: '開始2' },
      { label: '本番', msg: '本番のみ' },
    ],
    ticker_scene_map: {
      starting: 0,
      live: [1],
      intermission: null,
      ending: null,
    },
    current_ticker: '',
    ticker_speed: 80,
  };
  await h1.runSync();
  assert.ok(authFetchUsed > 0, 'syncServerTicker must use authFetch');

  const countBeforeShrunk = savedPosts.length;
  h1.triggerScene('ChatScene');
  h1.triggerScene('MusicScene');
  assert.strictEqual(savedPosts.length, countBeforeShrunk, 'shrunk live scenes must not trigger');
  h1.triggerScene('OnlyMain');
  assert.strictEqual(savedPosts[savedPosts.length - 1].current_ticker, '本番のみ');
  // 2件プリセットでも localEnv starting が動作する (4件未満フォールバックなし)
  h1.triggerScene('LocalStartPriority');
  assert.strictEqual(savedPosts[savedPosts.length - 1].current_ticker, '開始2');

  // T2: 認証なし応答・失敗応答で既存設定が消えない
  configPayload = { status: 'ok', current_ticker: '', ticker_speed: 80 };
  await h1.runSync();
  const countBeforeKeep = savedPosts.length;
  h1.triggerScene('OnlyMain');
  assert.strictEqual(savedPosts.length, countBeforeKeep + 1, 'unauth response must preserve cached sceneNames');

  // 2. 手動重複時の決定的な先勝ち照合（先勝ちが null ならフォールスルーしない）+ 未設定互換 (intermission=null)
  const h2Posts = [];
  const h2 = createTickerHarness({
    authFetchImpl: async (url, init) => {
      if (url === '/api/twitch/save-config') {
        h2Posts.push(JSON.parse(init.body));
        return { ok: true, status: 200, json: async () => ({ status: 'saved' }) };
      }
      return {
        ok: true,
        status: 200,
        json: async () => ({
          obs_scene_names: {
            starting: 'DupScene',
            liveMain: 'Live Main',
            liveChat: 'Live Chat',
            intermission: 'LegacyBreak',
            ending: 'DupScene',
          },
          ticker_presets: [
            { label: '開始', msg: 'S0' },
            { label: '通常', msg: 'L1' },
          ],
          ticker_scene_map: {
            starting: null,  // DupScene に先勝ちするが null -> ending へフォールスルーしない
            live: [1, 1],
            intermission: null,
            ending: 0,
          },
        }),
      };
    },
  });
  h2.resolveConfigReady(null);
  await h2.runSync();
  h2.triggerScene('DupScene');
  assert.strictEqual(h2Posts.length, 0, 'first-win null slot must not fall through to ending');
  h2.triggerScene('LegacyBreak');
  assert.strictEqual(h2Posts.length, 0, 'intermission null must not change ticker');

  // 3. T1: 進行中 syncServerTicker() がシーン切替後の表示を巻き戻さない + T5: onConnected はサーバー保存しない
  let resolveSlowSync = null;
  const h3Posts = [];
  const h3 = createTickerHarness({
    initialObsScene: 'Starting',
    authFetchImpl: async (url, init) => {
      if (url === '/api/twitch/save-config') {
        h3Posts.push(JSON.parse(init.body));
        return { ok: true, status: 200, json: async () => ({ status: 'saved' }) };
      }
      return new Promise((resolve) => {
        resolveSlowSync = () => resolve({
          ok: true,
          status: 200,
          json: async () => ({
            current_ticker: '古いサーバー文面',
            ticker_speed: 80,
            obs_scene_names: { starting: 'Starting', liveMain: 'Live Main', liveChat: 'Live Chat', ending: 'Ending' },
          }),
        });
      });
    },
  });
  h3.resolveConfigReady(null);
  await h3.triggerOnConnected();
  assert.strictEqual(h3Posts.length, 0, 'onConnected must not save to server');
  assert.ok(h3.item.textContent.includes('配信開始準備中'));

  const syncPromise = h3.runSync();
  // sync が進行中にシーン切替発火
  h3.triggerScene('Live Main');
  assert.ok(h3.item.textContent.includes('配信へのご参加ありがとうございます'));
  // 古い sync が後から返っても巻き戻らない
  resolveSlowSync();
  await syncPromise;
  assert.ok(
    h3.item.textContent.includes('配信へのご参加ありがとうございます'),
    'stale syncServerTicker response must not roll back scene ticker'
  );

  // 4. T1 (Round 1 Fix 3): Hub onSnapshot が env.configReady 待ち中に syncServerTicker が
  // current_ticker を反映した場合、tickerTextEpoch が進み onSnapshot がサーバー文面を上書きしない
  const h4 = createTickerHarness({
    authFetchImpl: async () => ({
      ok: true,
      status: 200,
      json: async () => ({
        current_ticker: '離席中です（サーバー優先）',
        ticker_speed: 80,
        obs_scene_names: { starting: 'Starting', liveMain: 'Live Main', liveChat: 'Live Chat', ending: 'Ending' },
      }),
    }),
  });
  const onConnPromise = h4.triggerOnConnected();
  await new Promise((r) => setTimeout(r, 10));
  // configReady 解決前に syncServerTicker が完了してサーバー文面を反映
  await h4.runSync();
  assert.ok(h4.item.textContent.includes('離席中です（サーバー優先）'));
  // 直後に configReady が解決して onSnapshot が続行しても上書きされない
  h4.resolveConfigReady(null);
  await onConnPromise;
  await new Promise((r) => setTimeout(r, 10));
  assert.ok(
    h4.item.textContent.includes('離席中です（サーバー優先）'),
    'onSnapshot must not overwrite current_ticker applied by syncServerTicker'
  );

  // 5. T1 (Round 1 Fix 3): syncServerTicker が設定適用後に遅れて解決した env.configReady が設定を上書きしない
  const h5Posts = [];
  const h5 = createTickerHarness({
    authFetchImpl: async (url, init) => {
      if (url === '/api/twitch/save-config') {
        h5Posts.push(JSON.parse(init.body));
        return { ok: true, status: 200, json: async () => ({ status: 'saved' }) };
      }
      return {
        ok: true,
        status: 200,
        json: async () => ({
          obs_scene_names: { starting: 'PolledStart', liveMain: 'PolledLive', liveChat: '', ending: 'PolledEnd' },
          ticker_presets: [{ label: '新', msg: '最新ポーリング文面' }],
          ticker_scene_map: { starting: 0, live: [0], intermission: null, ending: null },
          current_ticker: '',
          ticker_speed: 80,
        }),
      };
    },
  });
  await h5.runSync();
  // 遅れて古い env.configReady が解決
  h5.resolveConfigReady({
    obs_scene_names: { starting: 'StaleStart', liveMain: 'StaleLive', liveChat: '', ending: 'StaleEnd' },
    ticker_presets: [{ label: '旧', msg: '古いconfigReady文面' }],
    ticker_scene_map: { starting: 0, live: [0], intermission: null, ending: null },
  });
  await new Promise((r) => setTimeout(r, 10));
  h5.triggerScene('StaleLive');
  assert.strictEqual(h5Posts.length, 0, 'late env.configReady must not overwrite polled scene config');
  h5.triggerScene('PolledLive');
  assert.strictEqual(h5Posts.length, 1);
  assert.strictEqual(h5Posts[0].current_ticker, '最新ポーリング文面');
})().catch((e) => { console.error(e); process.exit(1); });
"""
        proc = subprocess.run(
            [node_bin, "-e", script],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(proc.returncode, 0, f"Ticker JS test failed:\n{proc.stdout}\n{proc.stderr}")

    def test_admin_js_ticker_scene_ui_flows_and_guards(self):
        node_bin = self._require_node()
        script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');
const code = fs.readFileSync('Admin/js/admin.js', 'utf8');

class FakeEl {
  constructor(tag = 'div', id = '') {
    this.tagName = String(tag).toUpperCase();
    this.id = id;
    this.className = '';
    this.textContent = '';
    this.value = '';
    this.type = '';
    this.hidden = false;
    this.disabled = false;
    this.style = {};
    this.dataset = {};
    this.children = [];
    this._listeners = {};
    const cls = new Set();
    this.classList = {
      add: (c) => cls.add(c),
      remove: (c) => cls.delete(c),
      toggle: (c, f) => { if (f) cls.add(c); else cls.delete(c); return Boolean(f); },
      contains: (c) => cls.has(c),
    };
  }
  set innerHTML(v) { if (v === '') this.children = []; }
  get innerHTML() { return ''; }
  appendChild(ch) { this.children.push(ch); return ch; }
  addEventListener(t, fn) { if (!this._listeners[t]) this._listeners[t] = []; this._listeners[t].push(fn); }
  click() { if (this.disabled) return; for (const fn of (this._listeners.click || [])) fn({ target: this, preventDefault() {} }); }
  dispatch(t) { for (const fn of (this._listeners[t] || [])) fn({ target: this, preventDefault() {} }); }
  setAttribute(k, v) { this[k] = v; }
  scrollIntoView() {}
}

function findAll(el, pred, acc = []) {
  if (!el) return acc;
  if (pred(el)) acc.push(el);
  for (const ch of (el.children || [])) findAll(ch, pred, acc);
  return acc;
}
function collectText(el) {
  if (!el) return '';
  return [el.textContent || '', ...(el.children || []).map(collectText)].join(' ');
}

function createAdminHarness(fetchImpl) {
  const byId = {};
  const document = {
    getElementById: (id) => { if (!byId[id]) byId[id] = new FakeEl('div', id); return byId[id]; },
    createElement: (tag) => new FakeEl(tag),
    createTextNode: (text) => ({ tagName: '#text', textContent: text, children: [] }),
    querySelectorAll: () => [],
    querySelector: () => null,
    addEventListener: () => {},
    hidden: false,
    activeElement: null,
    body: new FakeEl('body'),
  };
  const storage = new Map();
  const sandbox = {
    window: {
      location: { origin: 'http://localhost:8080', hostname: 'localhost', protocol: 'http:', port: '8080', hash: '' },
      addEventListener: () => {},
      open: () => {},
    },
    document,
    navigator: { clipboard: { writeText: async () => {} } },
    localStorage: { getItem: (k) => storage.get(k) || null, setItem: (k, v) => storage.set(k, String(v)) },
    fetch: fetchImpl,
    setTimeout,
    clearTimeout,
    BroadcastChannel: class { constructor() {} postMessage() {} close() {} },
    console,
  };
  sandbox.globalThis = sandbox;
  vm.runInNewContext(code, sandbox, { filename: 'Admin/js/admin.js' });
  return { byId, storage };
}

const flush = () => new Promise((r) => setTimeout(r, 25));

(async () => {
  // 1. Live 追加(上限5)・削除(下限1)・↑↓ペア移動・プリセット削除再計算・重複ブロック・保存ペイロード
  const savedBodies = [];
  let obsTestHandler = async () => ({ ok: true, port: 4455, scenes: ['OBS_Start', 'OBS_Game', 'OBS_Chat'], sources: [] });

  const h = createAdminHarness(async (url, opts) => {
    if (url === '/api/twitch/save-config') {
      savedBodies.push(JSON.parse(opts.body));
      return { ok: true, status: 200, json: async () => ({ status: 'saved' }) };
    }
    if (url === '/api/obs/test') {
      const data = await obsTestHandler();
      return { ok: true, status: 200, json: async () => data };
    }
    if (url.startsWith('/api/obs/status')) return { ok: true, status: 200, json: async () => ({ ok: true, port: 4455 }) };
    if (url.startsWith('/api/youtube/live/status')) return { ok: true, status: 200, json: async () => ({}) };
    return {
      ok: true,
      status: 200,
      json: async () => ({
        config_status: { status: 'ok' },
        obs_ws_port: 4455,
        obs_password_configured: true,
        redirect_uris: {
          twitch: 'http://localhost:8080/api/twitch/callback',
          twitcasting: 'http://localhost:8080/api/twitcasting/callback',
          youtube: 'http://localhost:8080/api/youtube/callback',
        },
        obs_scene_names: {
          starting: 'SavedMissingStart',
          liveMain: 'OBS_Game',
          liveChat: 'OBS_Chat',
          live3: 'OBS_Third',
          intermission: 'OBS_Break',
          ending: 'OBS_End',
          verticalMain: 'VerticalShouldNotAppear',
        },
        ticker_presets: [
          { label: '開始', msg: '開始M' },
          { label: '通常', msg: '通常M' },
          { label: '離席', msg: '離席M' },
          { label: '終了', msg: '終了M' },
          { label: '雑談', msg: '雑談M' },
        ],
        ticker_scene_map: null, // 未設定だが live3 が非空なので Live 3 件へ自動展開
        widget_styles: {},
        configured_widgets: {},
        enabled_widgets: {},
      }),
    };
  });
  await flush();
  assert.strictEqual(h.byId['server-status-badge'].textContent, '接続中', 'initial config load must succeed');

  // Aitum Vertical スロットは含まれず、live3 非空により初期 Live は 3 件
  assert.ok(!collectText(h.byId['ticker-scene-slots']).includes('VerticalShouldNotAppear'));
  assert.strictEqual(h.byId['ticker-scene-slots-live'].children.length, 3);

  // Live を 5 件まで追加 → 5 件で追加ボタン無効化
  h.byId['btn-ticker-add-live'].click();
  h.byId['btn-ticker-add-live'].click();
  assert.strictEqual(h.byId['ticker-scene-slots-live'].children.length, 5);
  assert.strictEqual(h.byId['btn-ticker-add-live'].disabled, true);

  // Live 2 のプリセットを #5 (index 4: 雑談) にしてから ↑ で Live 1 と入れ替え → ペア移動を確認
  const live2Row = h.byId['ticker-scene-slots-live'].children[1];
  const live2PresetSel = findAll(live2Row, (e) => e.className.includes('scene-preset-select'))[0];
  live2PresetSel.value = '4';
  live2PresetSel.dispatch('change');
  const live2UpBtn = findAll(live2Row, (e) => e.className.includes('scene-live-up'))[0];
  live2UpBtn.click();

  const newLive1Row = h.byId['ticker-scene-slots-live'].children[0];
  const newLive1SceneInp = findAll(newLive1Row, (e) => e.className.includes('scene-name-input'))[0];
  const newLive1PresetSel = findAll(newLive1Row, (e) => e.className.includes('scene-preset-select'))[0];
  assert.strictEqual(newLive1SceneInp.value, 'OBS_Chat', 'scene must move with Live row');
  assert.strictEqual(newLive1PresetSel.value, '4', 'presetIdx must move as a pair with scene');

  // プリセット一覧の 2 件目 (index 1: 通常、Live 2 に割当済み) を削除 → Live 2 が解除され、index 4 (雑談) は index 3 へシフト
  const presetDelBtns = findAll(h.byId['ticker-presets-list'], (e) => e.textContent === '削除');
  presetDelBtns[1].click();
  assert.ok(h.byId['toast-banner'].textContent.includes('Live 2'), 'deleting assigned preset must notify cleared slot');
  const live1AfterDel = h.byId['ticker-scene-slots-live'].children[0];
  const live2AfterDel = h.byId['ticker-scene-slots-live'].children[1];
  assert.strictEqual(findAll(live1AfterDel, (e) => e.className.includes('scene-preset-select'))[0].value, '3', 'index > deleted must shift -1');
  assert.strictEqual(findAll(live2AfterDel, (e) => e.className.includes('scene-preset-select'))[0].value, '', 'deleted index must become null');

  // OBS シーン取得 (T1 世代確認 + T2 未検出シーン保持)
  let resolveOldFetch = null;
  let fetchCount = 0;
  obsTestHandler = () => {
    fetchCount += 1;
    if (fetchCount === 1) {
      return new Promise((r) => { resolveOldFetch = () => r({ ok: true, port: 4455, scenes: ['StaleScene'] }); });
    }
    return Promise.resolve({ ok: true, port: 4455, scenes: ['OBS_Game', 'OBS_Chat'] });
  };
  h.byId['btn-ticker-fetch-scenes'].click();
  // 2回目をすぐ実行（ボタン一時無効だが別経路テストのため直接再有効化相当ではなく 2回目完了後に 1回目を解決）
  h.byId['btn-ticker-fetch-scenes'].disabled = false;
  h.byId['btn-ticker-fetch-scenes'].click();
  await flush();
  resolveOldFetch();
  await flush();
  assert.ok(h.byId['ticker-obs-scenes-badge'].textContent.includes('2 件'), 'stale OBS scene fetch must be ignored');
  // 未検出の SavedMissingStart が消えずに選択肢と警告バッジに保持される
  const startRow = h.byId['ticker-scene-slot-starting'].children[0];
  const startMissingBadge = findAll(startRow, (e) => e.textContent === '現在の OBS に未検出')[0];
  assert.strictEqual(startMissingBadge.hidden, false, 'missing scene badge must be visible');
  const startSelect = findAll(startRow, (e) => e.className.includes('scene-name-select'))[0];
  assert.strictEqual(startSelect.value, 'SavedMissingStart', 'missing saved scene must be preserved');

  // 重複シーン名入力 → 警告表示・両保存ボタン無効化・送信ブロック (Round 1 Fix 1)
  const interRow = h.byId['ticker-scene-slot-intermission'].children[0];
  const interInp = findAll(interRow, (e) => e.className.includes('scene-name-input'))[0];
  interInp.value = 'OBS_Chat';
  interInp.dispatch('input');
  assert.strictEqual(h.byId['ticker-scene-dup-warning'].hidden, false);
  assert.strictEqual(h.byId['btn-ticker-save-scene-map'].disabled, true);
  assert.strictEqual(h.byId['btn-ticker-save-presets'].disabled, true, 'duplicate scene must also disable preset save button');
  h.byId['btn-ticker-save-scene-map'].click();
  h.byId['btn-ticker-save-presets'].click();
  // disabled を強制解除してクリックしてもハンドラ側重複チェックでブロックされること
  h.byId['btn-ticker-save-presets'].disabled = false;
  h.byId['btn-ticker-save-presets'].click();
  await flush();
  assert.strictEqual(savedBodies.length, 0, 'duplicate scene must block both save buttons');
  assert.strictEqual(h.byId['btn-ticker-save-presets'].disabled, true, 'duplicate check must re-disable preset save button');

  // 重複を解消し、Live を 1 件まで削除（1 件で削除ボタン無効化）して
  // 「プリセットを保存」ボタン経由でも obs_scene_names と ticker_scene_map が整合して原子保存されることを確認 (Round 1 Fix 1)
  interInp.value = 'OBS_Break';
  interInp.dispatch('input');
  assert.strictEqual(h.byId['ticker-scene-dup-warning'].hidden, true);
  assert.strictEqual(h.byId['btn-ticker-save-presets'].disabled, false);
  assert.strictEqual(h.byId['btn-ticker-save-scene-map'].disabled, false);
  while (h.byId['ticker-scene-slots-live'].children.length > 1) {
    const lastRow = h.byId['ticker-scene-slots-live'].children[h.byId['ticker-scene-slots-live'].children.length - 1];
    findAll(lastRow, (e) => e.className.includes('scene-live-del'))[0].click();
  }
  assert.strictEqual(h.byId['ticker-scene-slots-live'].children.length, 1);
  const onlyLiveDelBtn = findAll(h.byId['ticker-scene-slots-live'].children[0], (e) => e.className.includes('scene-live-del'))[0];
  assert.strictEqual(onlyLiveDelBtn.disabled, true, 'last Live row delete button must be disabled');

  h.byId['btn-ticker-save-presets'].click();
  await flush();
  assert.strictEqual(savedBodies.length, 1);
  const sentFromPresets = savedBodies[0];
  assert.strictEqual(sentFromPresets.obs_scene_names.starting, 'SavedMissingStart');
  assert.strictEqual(sentFromPresets.obs_scene_names.liveMain, 'OBS_Chat');
  assert.strictEqual(sentFromPresets.obs_scene_names.liveChat, '', 'preset save after Live shrink must clear liveChat');
  assert.strictEqual(sentFromPresets.obs_scene_names.live3, '', 'preset save after Live shrink must clear live3');
  assert.strictEqual(sentFromPresets.obs_scene_names.live4, '');
  assert.strictEqual(sentFromPresets.obs_scene_names.live5, '');
  assert.strictEqual(sentFromPresets.obs_scene_names.intermission, 'OBS_Break');
  assert.strictEqual(sentFromPresets.obs_scene_names.ending, 'OBS_End');
  assert.strictEqual('verticalMain' in sentFromPresets.obs_scene_names, false, 'must not send verticalMain');
  assert.deepStrictEqual(sentFromPresets.ticker_scene_map.live, [3]);
  assert.ok(Array.isArray(sentFromPresets.ticker_presets) && sentFromPresets.ticker_presets.length === 4);

  // 「シーン連動設定を保存」ボタンも同じ原子ペイロードを送信する
  h.byId['btn-ticker-save-scene-map'].click();
  await flush();
  assert.strictEqual(savedBodies.length, 2);
  assert.deepStrictEqual(savedBodies[1], sentFromPresets);

  // 1b. Round 1 Fix 2: btn-common-obs-test と btn-ticker-fetch-scenes の競合
  // (a) 共通設定 OBS 接続テスト開始後に ticker シーン取得が開始・先行完了 → 遅れた共通テスト応答は無視
  let resolveCommonSlow = null;
  let raceCall = 0;
  obsTestHandler = () => {
    raceCall += 1;
    if (raceCall === 1) {
      return new Promise((r) => {
        resolveCommonSlow = () => r({ ok: true, port: 4455, scenes: ['StaleCommonOnly'] });
      });
    }
    return Promise.resolve({ ok: true, port: 4455, scenes: ['FreshA', 'FreshB'] });
  };
  h.byId['btn-common-obs-test'].click();
  h.byId['btn-ticker-fetch-scenes'].click();
  await flush();
  assert.ok(h.byId['ticker-obs-scenes-badge'].textContent.includes('2 件'));
  assert.strictEqual(h.byId['btn-ticker-fetch-scenes'].disabled, false);
  resolveCommonSlow();
  await flush();
  assert.ok(
    h.byId['ticker-obs-scenes-badge'].textContent.includes('2 件'),
    'late btn-common-obs-test response must not overwrite newer ticker scene fetch'
  );
  assert.strictEqual(h.byId['btn-ticker-fetch-scenes'].disabled, false);

  // (b) ticker シーン取得が進行中に btn-common-obs-test が開始・先行完了 → その後 ticker 取得が終了しても
  //     古い ticker 応答は無視され、かつ btn-ticker-fetch-scenes.disabled が false へ復帰すること（固着しない）
  let resolveTickerSlow = null;
  raceCall = 0;
  obsTestHandler = () => {
    raceCall += 1;
    if (raceCall === 1) {
      return new Promise((r) => {
        resolveTickerSlow = () => r({ ok: true, port: 4455, scenes: ['StaleTickerOnly'] });
      });
    }
    return Promise.resolve({ ok: true, port: 4455, scenes: ['Common1', 'Common2', 'Common3'] });
  };
  h.byId['btn-ticker-fetch-scenes'].click();
  assert.strictEqual(h.byId['btn-ticker-fetch-scenes'].disabled, true, 'fetch button must be disabled while in flight');
  h.byId['btn-common-obs-test'].click();
  await flush();
  assert.ok(h.byId['ticker-obs-scenes-badge'].textContent.includes('3 件'));
  resolveTickerSlow();
  await flush();
  assert.ok(
    h.byId['ticker-obs-scenes-badge'].textContent.includes('3 件'),
    'stale ticker fetch finishing after common test must not overwrite scenes'
  );
  assert.strictEqual(
    h.byId['btn-ticker-fetch-scenes'].disabled,
    false,
    'btn-ticker-fetch-scenes must not stay stuck disabled after epoch advanced by common obs test'
  );

  // 2. OBS シーン一覧が空 (0 件) でも既存シーン設定を保持する (T2)
  obsTestHandler = async () => ({ ok: true, port: 4455, scenes: [], sources: [] });
  h.byId['btn-ticker-fetch-scenes'].click();
  await flush();
  assert.ok(h.byId['ticker-obs-scenes-badge'].textContent.includes('0 件'));
  const startRowAfterEmpty = h.byId['ticker-scene-slot-starting'].children[0];
  assert.strictEqual(
    findAll(startRowAfterEmpty, (e) => e.className.includes('scene-name-input'))[0].value,
    'SavedMissingStart',
    'empty OBS scenes response must preserve existing scene name'
  );

  // 3. OBS 未接続でも既存値が消えず、手動編集・反映・シーン連動保存が動作する
  obsTestHandler = async () => ({ ok: false, reason: 'not_running', message: 'OBS が起動していません' });
  h.byId['btn-ticker-fetch-scenes'].click();
  await flush();
  assert.ok(h.byId['ticker-obs-scenes-badge'].textContent.includes('未接続'));
  h.byId['ticker-text-input'].value = '手動メッセージ';
  h.byId['btn-ticker-apply'].click();
  await flush();
  assert.strictEqual(savedBodies[savedBodies.length - 1].current_ticker, '手動メッセージ');

  // 4. プリセットラベル変更がシーン割り当てセレクトにリアルタイム反映される
  const firstPresetLabelInp = findAll(h.byId['ticker-presets-list'].children[0], (e) => e.tagName === 'INPUT')[0];
  firstPresetLabelInp.value = '変更後開始ラベル';
  firstPresetLabelInp.dispatch('input');
  const startPresetSel = findAll(h.byId['ticker-scene-slot-starting'].children[0], (e) => e.className.includes('scene-preset-select'))[0];
  assert.ok(
    startPresetSel.children.some((opt) => opt.textContent.includes('変更後開始ラベル')),
    'preset label edit must update scene preset select options'
  );

  // 5. 壊れた config 時はシーン連動設定の保存もブロックされる
  const corruptSaves = [];
  const hCorrupt = createAdminHarness(async (url, opts) => {
    if (url === '/api/twitch/save-config') {
      corruptSaves.push(JSON.parse(opts.body));
      return { ok: true, status: 200, json: async () => ({ status: 'saved' }) };
    }
    if (url.startsWith('/api/obs/status')) return { ok: true, status: 200, json: async () => ({ ok: false }) };
    if (url.startsWith('/api/youtube/live/status')) return { ok: true, status: 200, json: async () => ({}) };
    return {
      ok: true,
      status: 200,
      json: async () => ({
        config_status: { status: 'corrupt', error: 'broken' },
        obs_ws_port: 4455,
        redirect_uris: { twitch: '', twitcasting: '', youtube: '' },
        ticker_presets: [{ label: 'P1', msg: 'M1' }],
        widget_styles: {},
        configured_widgets: {},
        enabled_widgets: {},
      }),
    };
  });
  await flush();
  hCorrupt.byId['btn-ticker-save-scene-map'].click();
  await flush();
  assert.strictEqual(corruptSaves.length, 0, 'corrupt config must block scene map save');
})().catch((e) => { console.error(e); process.exit(1); });
"""
        proc = subprocess.run(
            [node_bin, "-e", script],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(proc.returncode, 0, f"Admin JS test failed:\n{proc.stdout}\n{proc.stderr}")


if __name__ == "__main__":
    unittest.main()

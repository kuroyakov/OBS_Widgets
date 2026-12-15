"""
統合管理画面・初回セットアップウィザード・見た目設定・OBS接続テスト API のテスト (Issue #154)
- ルーティング (Public `/` -> /Admin/, Private `/` -> /Controller/, /admin/, 既存 settings.html 200)
- ウィザード状態遷移 (wizard_completed, enabled_widgets) と T2 保全・T3 検証・T4 破損耐性
- widget_styles (clock / ticker / stamp_alert / comment_viewer) の保存・部分更新・境界検証・カスタム CSS サニタイズ
- お知らせバー (current_ticker / ticker_speed / ticker_presets) の保存・検証
- POST /api/obs/test の権限 (localhost/トークン許可、LAN未認証403)、成功、失敗理由分類、秘密非露出
- JS 構文検証 (node --check, タイムアウト付き) と UI 静的チェック
"""

import http.client
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

from server import config as server_config
from server import handler as server_handler
from server.obs_ws import ObsWebSocketClient, ObsWsError

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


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
        resp_headers = dict(resp.getheaders())
        resp.close()
        return resp.status, resp_headers, data
    finally:
        conn.close()


class _AdminServerTestBase(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_config_file = server_config.CONFIG_FILE
        self._orig_env_local = server_config.ENV_LOCAL_JS_FILE
        self._orig_cache = dict(server_config._CONFIG_CACHE)

        self.config_path = os.path.join(self._tmpdir.name, "twitch_config.json")
        server_config.CONFIG_FILE = self.config_path
        server_config.ENV_LOCAL_JS_FILE = os.path.join(self._tmpdir.name, "missing-env.local.js")
        server_config._CONFIG_CACHE["key"] = None
        server_config._CONFIG_CACHE["value"] = None
        server_config._CONFIG_CACHE["status"] = None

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
        self._tmpdir.cleanup()


class TestAdminRouting(_AdminServerTestBase):
    def test_public_root_redirects_to_admin_and_serves_200(self):
        with mock.patch.object(server_handler, "_CONTROLLER_ENABLED", False):
            status, headers, _ = _http_request(self.port, "GET", "/")
            self.assertEqual(status, 302)
            self.assertEqual(headers.get("Location"), "/Admin/")

            status2, _, body2 = _http_request(self.port, "GET", "/Admin/")
            self.assertEqual(status2, 200)
            self.assertIn("配信ウィジェット 管理画面", body2.decode("utf-8"))

    def test_private_root_keeps_controller_redirect_and_admin_alias_works(self):
        with mock.patch.object(server_handler, "_CONTROLLER_ENABLED", True):
            status, headers, _ = _http_request(self.port, "GET", "/")
            self.assertEqual(status, 302)
            self.assertEqual(headers.get("Location"), "/Controller/")

            st_redir, hdr_redir, _ = _http_request(self.port, "GET", "/admin")
            self.assertEqual(st_redir, 302)
            self.assertEqual(hdr_redir.get("Location"), "/admin/")

            st_admin, _, body_admin = _http_request(self.port, "GET", "/admin/")
            self.assertEqual(st_admin, 200)
            self.assertIn("配信ウィジェット 管理画面", body_admin.decode("utf-8"))

            st_css, _, _ = _http_request(self.port, "GET", "/admin/css/admin.css")
            self.assertEqual(st_css, 200)

            st_head, _, _ = _http_request(self.port, "HEAD", "/admin/")
            self.assertEqual(st_head, 200)

    def test_existing_settings_pages_remain_200_with_admin_link(self):
        for path in (
            "/CommentViewer/settings.html",
            "/PngTuber/settings.html",
            "/VoiceCommand/settings.html",
        ):
            status, _, body = _http_request(self.port, "GET", path)
            self.assertEqual(status, 200, f"{path} should return 200")
            self.assertIn('href="/admin/"', body.decode("utf-8"), f"{path} should link to /admin/")


class TestWizardAndStyleConfig(_AdminServerTestBase):
    def test_wizard_state_transition_and_t2_preservation(self):
        # 既存設定をあらかじめ保存しておく
        server_config.save_twitch_config({
            "obs_password": "secret-obs-pw",
            "client_id": "cid-123",
            "streamer_name": "InitialName",
        })

        # 初期状態確認
        st, _, raw = _http_request(self.port, "GET", "/api/config")
        self.assertEqual(st, 200)
        cfg = json.loads(raw.decode("utf-8"))
        self.assertFalse(cfg["wizard_completed"])
        self.assertTrue(cfg["obs_password_configured"])
        self.assertEqual(set(cfg["enabled_widgets"].keys()), set(server_config.KNOWN_WIDGET_IDS))

        # ウィザード完了保存
        st2, _, _ = _http_request(self.port, "POST", "/api/twitch/save-config", body={
            "enabled_widgets": {"clock": True, "ticker": True, "stamp_alert": False},
            "wizard_completed": True,
            "streamer_name": "UpdatedName",
        })
        self.assertEqual(st2, 200)

        # 後から個別機能を有効化（他機能のトグルや既存秘密設定を失わない: T2）
        st3, _, _ = _http_request(self.port, "POST", "/api/twitch/save-config", body={
            "enabled_widgets": {"stamp_alert": True},
        })
        self.assertEqual(st3, 200)

        saved = server_config.load_twitch_config()
        self.assertTrue(saved["wizard_completed"])
        self.assertTrue(saved["enabled_widgets"]["clock"])
        self.assertTrue(saved["enabled_widgets"]["ticker"])
        self.assertTrue(saved["enabled_widgets"]["stamp_alert"])
        self.assertEqual(saved["obs_password"], "secret-obs-pw")
        self.assertEqual(saved["client_id"], "cid-123")
        self.assertEqual(saved["streamer_name"], "UpdatedName")

    def test_widget_styles_partial_save_and_reflection_in_api_config(self):
        # clock のみ更新
        st1, _, _ = _http_request(self.port, "POST", "/api/twitch/save-config", body={
            "widget_styles": {
                "clock": {
                    "preset": "neon",
                    "text_color": "#ABC",
                    "bg_opacity": 0.5,
                    "time_font_size": 52,
                    "position": "top-right",
                    "custom_css": ".clock-card { letter-spacing: 0.08em; }",
                },
            },
        })
        self.assertEqual(st1, 200)

        # ticker のみ更新（clock の設定が消えないこと: T2）
        st2, _, _ = _http_request(self.port, "POST", "/api/twitch/save-config", body={
            "widget_styles": {
                "ticker": {
                    "preset": "warm",
                    "position": "top",
                    "badge_text": "LIVE",
                    "bar_height": 64,
                },
            },
            "current_ticker": "本日のお知らせテキスト",
            "ticker_speed": 110,
            "ticker_presets": [
                {"label": "開始", "msg": "開始準備中"},
                {"label": "通常", "msg": "ようこそ"},
            ],
        })
        self.assertEqual(st2, 200)

        st3, _, raw = _http_request(self.port, "GET", "/api/config")
        self.assertEqual(st3, 200)
        cfg = json.loads(raw.decode("utf-8"))
        self.assertEqual(cfg["widget_styles"]["clock"]["preset"], "neon")
        self.assertEqual(cfg["widget_styles"]["clock"]["text_color"], "#aabbcc")
        self.assertEqual(cfg["widget_styles"]["clock"]["position"], "top-right")
        self.assertEqual(cfg["widget_styles"]["ticker"]["position"], "top")
        self.assertEqual(cfg["widget_styles"]["ticker"]["badge_text"], "LIVE")
        self.assertEqual(cfg["current_ticker"], "本日のお知らせテキスト")
        self.assertEqual(cfg["ticker_speed"], 110)
        self.assertEqual(len(cfg["ticker_presets"]), 2)

    def test_t3_validation_rejects_invalid_inputs_without_side_effects(self):
        server_config.save_twitch_config({"streamer_name": "Before"})
        with open(self.config_path, "r", encoding="utf-8") as f:
            before_raw = f.read()

        invalid_payloads = [
            {"wizard_completed": "false"},
            {"wizard_completed": 1},
            {"enabled_widgets": "clock"},
            {"enabled_widgets": {"unknown_widget": True}},
            {"enabled_widgets": {"clock": "true"}},
            {"widget_styles": {"unknown": {}}},
            {"widget_styles": {"clock": {"unknown_key": 1}}},
            {"widget_styles": {"clock": {"text_color": "red"}}},
            {"widget_styles": {"clock": {"text_color": "#12345"}}},
            {"widget_styles": {"clock": {"bg_opacity": 1.5}}},
            {"widget_styles": {"clock": {"bg_opacity": True}}},
            {"widget_styles": {"clock": {"time_font_size": 999}}},
            {"widget_styles": {"clock": {"position": "middle"}}},
            {"widget_styles": {"clock": {"custom_css": "@import url('http://evil.example/a.css');"}}},
            {"widget_styles": {"clock": {"custom_css": "body { background: url(http://evil.example/x); }"}}},
            {"widget_styles": {"clock": {"custom_css": "body { width: expression(alert(1)); }"}}},
            {"widget_styles": {"clock": {"custom_css": "</style><script>alert(1)</script>"}}},
            {"widget_styles": {"clock": {"custom_css": "a" * 4001}}},
            {"widget_styles": {"stamp_alert": {"duration_sec": 0.5}}},
            {"widget_styles": {"comment_viewer": {"preset": "invalid"}}},
            {"ticker_speed": 5},
            {"ticker_speed": 999},
            {"ticker_speed": True},
            {"current_ticker": "x" * 501},
            {"ticker_presets": [{"label": "a", "msg": "b"}] * 21},
        ]

        for payload in invalid_payloads:
            st, _, raw = _http_request(self.port, "POST", "/api/twitch/save-config", body=payload)
            self.assertEqual(st, 400, f"Expected 400 for {payload!r}, got {st}: {raw}")

        with open(self.config_path, "r", encoding="utf-8") as f:
            after_raw = f.read()
        self.assertEqual(before_raw, after_raw, "Rejected payloads must not modify config file")

    def test_t4_malformed_on_disk_fields_normalize_safely(self):
        with open(self.config_path, "w", encoding="utf-8") as f:
            json.dump({
                "wizard_completed": "yes",
                "enabled_widgets": {"clock": "nope", "ticker": True},
                "widget_styles": {
                    "clock": {"text_color": "not-a-color", "time_font_size": 9999, "preset": "neon"},
                },
            }, f)
        server_config._CONFIG_CACHE["key"] = None
        cfg = server_config.load_twitch_config()
        self.assertFalse(cfg["wizard_completed"])
        self.assertTrue(cfg["enabled_widgets"]["ticker"])
        self.assertEqual(cfg["widget_styles"]["clock"]["preset"], "neon")
        self.assertEqual(cfg["widget_styles"]["clock"]["text_color"], "#ffffff")
        self.assertEqual(cfg["widget_styles"]["clock"]["time_font_size"], 46)


class TestObsConnectionTestApi(_AdminServerTestBase):
    def test_lan_unauthenticated_and_bad_origin_return_403_without_calling_obs(self):
        with mock.patch.object(server_handler, "_ObsWebSocketClient", autospec=True) as mock_cls:
            # LAN 未認証 -> 403
            with mock.patch.object(server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False):
                st, _, _ = _http_request(self.port, "POST", "/api/obs/test", body={})
                self.assertEqual(st, 403)

            # Origin: null -> 403
            st_null, _, _ = _http_request(
                self.port, "POST", "/api/obs/test", body={}, headers={"Origin": "null"}
            )
            self.assertEqual(st_null, 403)

            # 越境 Origin (トークンなし) -> 403
            st_xorig, _, _ = _http_request(
                self.port, "POST", "/api/obs/test", body={}, headers={"Origin": "https://evil.example"}
            )
            self.assertEqual(st_xorig, 403)

            mock_cls.assert_not_called()

    def test_lan_with_valid_token_and_localhost_succeed(self):
        token = server_config.get_or_create_api_token()
        server_config.save_twitch_config({"obs_password": "saved-secret-password", "obs_ws_port": 4455})

        fake_client = mock.create_autospec(ObsWebSocketClient, instance=True)
        fake_client.__enter__.return_value = fake_client
        fake_client.__exit__.return_value = False
        fake_client.get_scene_list.return_value = [{"sceneName": "Starting"}, {"sceneName": "Live Main"}]
        fake_client.get_input_list.return_value = [{"inputName": "Mic/Aux", "inputKind": "wasapi_input_capture"}]

        with mock.patch.object(server_handler, "_ObsWebSocketClient", return_value=fake_client) as mock_cls:
            with mock.patch.object(server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False):
                st, _, raw = _http_request(
                    self.port,
                    "POST",
                    "/api/obs/test",
                    body={},
                    headers={"X-Widget-Token": token},
                )
            self.assertEqual(st, 200)
            data = json.loads(raw.decode("utf-8"))
            self.assertTrue(data["ok"])
            self.assertEqual(data["port"], 4455)
            self.assertEqual(data["scenes"], ["Starting", "Live Main"])
            self.assertEqual(data["sources"], [{"name": "Mic/Aux", "kind": "wasapi_input_capture"}])
            # 秘密情報がレスポンスに含まれないこと
            self.assertNotIn("saved-secret-password", raw.decode("utf-8"))
            # 保存済みパスワードがフォールバックで渡されていること
            _, kwargs = mock_cls.call_args
            self.assertEqual(kwargs["host"], server_config.OBS_WS_UPSTREAM_HOST)
            self.assertEqual(kwargs["port"], 4455)
            self.assertEqual(kwargs["password"], "saved-secret-password")

    def test_obs_test_failure_reasons_classified(self):
        cases = [
            (ObsWsError("OBS WebSocket へ接続できません: [Errno 111] Connection refused"), "not_running"),
            (ObsWsError("WebSocket が閉じられました (code=4009: Authentication failed.)"), "auth_failed"),
            (ObsWsError("WebSocket 受信がタイムアウトしました"), "timeout"),
            (ObsWsError("WebSocket ハンドシェイク失敗: HTTP/1.1 400 Bad Request"), "protocol_error"),
        ]
        for exc, expected_reason in cases:
            fake_client = mock.create_autospec(ObsWebSocketClient, instance=True)
            fake_client.__enter__.side_effect = exc
            with mock.patch.object(server_handler, "_ObsWebSocketClient", return_value=fake_client):
                st, _, raw = _http_request(
                    self.port, "POST", "/api/obs/test", body={"obs_ws_port": 4455, "obs_password": "wrong"}
                )
            self.assertEqual(st, 200)
            data = json.loads(raw.decode("utf-8"))
            self.assertFalse(data["ok"])
            self.assertEqual(data["reason"], expected_reason)
            self.assertNotIn("wrong", raw.decode("utf-8"))

    def test_obs_test_rejects_invalid_port_without_connecting(self):
        with mock.patch.object(server_handler, "_ObsWebSocketClient", autospec=True) as mock_cls:
            for bad_port in (0, 70000, "4455", True):
                st, _, _ = _http_request(self.port, "POST", "/api/obs/test", body={"obs_ws_port": bad_port})
                self.assertEqual(st, 400)
            mock_cls.assert_not_called()


class TestAdminUiAndJsSyntax(unittest.TestCase):
    def test_admin_ui_uses_confirmed_feature_names_and_password_inputs(self):
        with open(os.path.join(REPO_ROOT, "Admin", "index.html"), "r", encoding="utf-8") as f:
            html = f.read()
        with open(os.path.join(REPO_ROOT, "Admin", "js", "admin.js"), "r", encoding="utf-8") as f:
            js = f.read()

        confirmed_names = (
            "コメント＆リスナー管理",
            "PNGアバター",
            "音声コマンド",
            "安心画面共有＋注記",
            "時計",
            "お知らせバー",
            "スタンプ演出",
            "MIDI鍵盤表示",
            "エンドロール",
        )
        for name in confirmed_names:
            self.assertIn(name, js, f"Confirmed feature name missing in admin.js: {name}")

        # OBS パスワード欄は type="password" であること
        self.assertIn('id="wiz-obs-password" type="password"', html)
        self.assertIn('id="common-obs-password" type="password"', html)

    def test_js_files_syntax_with_node_check(self):
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node binary is not available in PATH")
        js_files = (
            os.path.join(REPO_ROOT, "Admin", "js", "admin.js"),
            os.path.join(REPO_ROOT, "shared", "widget-style.js"),
            os.path.join(REPO_ROOT, "Clock", "js", "clock.js"),
            os.path.join(REPO_ROOT, "Ticker", "js", "info.js"),
            os.path.join(REPO_ROOT, "StampAlert_Twitch", "js", "app.js"),
            os.path.join(REPO_ROOT, "CommentViewer", "js", "state-settings.js"),
        )
        for path in js_files:
            proc = subprocess.run(
                [node_bin, "--check", path],
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(proc.returncode, 0, f"node --check failed for {path}: {proc.stderr}")


if __name__ == "__main__":
    unittest.main()

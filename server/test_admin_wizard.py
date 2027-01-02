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
import time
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

            st_head_redir, hdr_head_redir, _ = _http_request(self.port, "HEAD", "/admin")
            self.assertEqual(st_head_redir, 302)
            self.assertEqual(hdr_head_redir.get("Location"), "/admin/")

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

    def test_obs_test_use_empty_password_overrides_saved_password(self):
        server_config.save_twitch_config({"obs_password": "saved-secret-password", "obs_ws_port": 4455})

        fake_client = mock.create_autospec(ObsWebSocketClient, instance=True)
        fake_client.__enter__.return_value = fake_client
        fake_client.__exit__.return_value = False
        fake_client.get_scene_list.return_value = [{"sceneName": "Live Main"}]
        fake_client.get_input_list.return_value = []

        # 1. use_empty_password=True (obs_password 未指定) -> 空パスワードで接続
        with mock.patch.object(server_handler, "_ObsWebSocketClient", return_value=fake_client) as mock_cls:
            st, _, raw = _http_request(
                self.port, "POST", "/api/obs/test", body={"use_empty_password": True}
            )
            self.assertEqual(st, 200)
            self.assertTrue(json.loads(raw.decode("utf-8"))["ok"])
            self.assertEqual(mock_cls.call_args.kwargs["password"], "")

        # 2. use_empty_password=True + obs_password="" -> 空パスワードで接続
        with mock.patch.object(server_handler, "_ObsWebSocketClient", return_value=fake_client) as mock_cls:
            st, _, raw = _http_request(
                self.port, "POST", "/api/obs/test", body={"obs_password": "", "use_empty_password": True}
            )
            self.assertEqual(st, 200)
            self.assertTrue(json.loads(raw.decode("utf-8"))["ok"])
            self.assertEqual(mock_cls.call_args.kwargs["password"], "")

        # 3. use_empty_password なし + obs_password="" -> 保存済みパスワードへフォールバック
        with mock.patch.object(server_handler, "_ObsWebSocketClient", return_value=fake_client) as mock_cls:
            st, _, raw = _http_request(
                self.port, "POST", "/api/obs/test", body={"obs_password": ""}
            )
            self.assertEqual(st, 200)
            self.assertTrue(json.loads(raw.decode("utf-8"))["ok"])
            self.assertEqual(mock_cls.call_args.kwargs["password"], "saved-secret-password")
            self.assertNotIn("saved-secret-password", raw.decode("utf-8"))


class TestObsStatusProbeApi(_AdminServerTestBase):
    """GET /api/obs/status の権限・認証疎通・分類・キャッシュ・singleflight 検証 (Issue #184)。"""

    def setUp(self):
        super().setUp()
        server_handler._invalidate_obs_status_cache()

    def test_obs_status_auth_and_origin_guards(self):
        mock_cls = mock.MagicMock()
        with mock.patch.object(server_handler, "_OBS_WS_CLIENT_ENABLED", True), \
             mock.patch.object(server_handler, "_ObsWebSocketClient", mock_cls):
            with mock.patch.object(server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False):
                st, _, raw = _http_request(self.port, "GET", "/api/obs/status")
                self.assertEqual(st, 403)
                self.assertEqual(json.loads(raw.decode("utf-8")).get("error"), "Forbidden")

                st_bad, _, raw_bad = _http_request(
                    self.port, "GET", "/api/obs/status", headers={"X-Widget-Token": "wrong-token"}
                )
                self.assertEqual(st_bad, 403)
                self.assertEqual(json.loads(raw_bad.decode("utf-8")).get("error"), "Forbidden")

            for headers in (
                {"Origin": "null"},
                {"Origin": "https://evil.example"},
            ):
                st, _, raw = _http_request(self.port, "GET", "/api/obs/status", headers=headers)
                self.assertEqual(st, 403, f"expected 403 for {headers}")
                self.assertEqual(json.loads(raw.decode("utf-8")).get("error"), "Forbidden")
            mock_cls.assert_not_called()

    def test_obs_status_connects_and_closes_without_scene_or_input_queries(self):
        token = server_config.get_or_create_api_token()
        mock_client = mock.MagicMock()
        mock_client.__enter__.return_value = mock_client
        mock_client.__exit__.return_value = False
        with mock.patch.object(server_handler, "_OBS_WS_CLIENT_ENABLED", True), \
             mock.patch.object(server_handler, "_ObsWebSocketClient", return_value=mock_client) as mock_cls:
            st, _, raw = _http_request(self.port, "GET", "/api/obs/status")
            self.assertEqual(st, 200)
            data = json.loads(raw.decode("utf-8"))
            self.assertTrue(data["ok"])
            self.assertEqual(data["reason"], "ok")
            self.assertFalse(data["cached"])
            self.assertIn("checked_at", data)
            self.assertLessEqual(mock_cls.call_args.kwargs["timeout"], 2.0)
            mock_client.get_scene_list.assert_not_called()
            mock_client.get_input_list.assert_not_called()

            # 有効トークン付き LAN 端末からも許可される（キャッシュヒット）
            with mock.patch.object(server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False):
                st_lan, _, raw_lan = _http_request(
                    self.port,
                    "GET",
                    "/api/obs/status",
                    headers={"X-Widget-Token": token},
                )
            self.assertEqual(st_lan, 200)
            data_lan = json.loads(raw_lan.decode("utf-8"))
            self.assertTrue(data_lan["ok"])
            self.assertTrue(data_lan["cached"])
            self.assertEqual(mock_cls.call_count, 1)

    def test_obs_status_failure_reasons_and_no_secret_leak(self):
        server_config.save_twitch_config({"obs_ws_port": 4455, "obs_password": "super-secret-obs-pw"})
        cases = (
            (RuntimeError("WebSocket closed with code=4009 authentication failed super-secret-obs-pw"), "auth_failed"),
            (ConnectionRefusedError("connection refused"), "not_running"),
            (TimeoutError("timed out"), "timeout"),
            (RuntimeError("ハンドシェイク失敗 hello error"), "protocol_error"),
            (RuntimeError("unexpected failure super-secret-obs-pw"), "connection_error"),
        )
        for exc, expected_reason in cases:
            server_handler._invalidate_obs_status_cache()
            with mock.patch.object(server_handler, "_OBS_WS_CLIENT_ENABLED", True), \
                 mock.patch.object(server_handler, "_ObsWebSocketClient", side_effect=exc):
                st, _, raw = _http_request(self.port, "GET", "/api/obs/status?force=1")
                self.assertEqual(st, 200)
                text = raw.decode("utf-8")
                data = json.loads(text)
                self.assertFalse(data["ok"])
                self.assertEqual(data["reason"], expected_reason)
                self.assertNotIn("super-secret-obs-pw", text)

    def test_obs_status_cache_force_invalidation_and_singleflight(self):
        call_count = 0
        count_lock = threading.Lock()
        entered = threading.Event()
        release = threading.Event()

        class SlowObsClient:
            def __init__(self, **kwargs):
                nonlocal call_count
                with count_lock:
                    call_count += 1
                entered.set()
                release.wait(timeout=2.0)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        with mock.patch.object(server_handler, "_OBS_WS_CLIENT_ENABLED", True), \
             mock.patch.object(server_handler, "_ObsWebSocketClient", SlowObsClient):
            results = []
            threads = []
            for _ in range(3):
                t = threading.Thread(
                    target=lambda: results.append(_http_request(self.port, "GET", "/api/obs/status"))
                )
                threads.append(t)
                t.start()
            self.assertTrue(entered.wait(timeout=2.0))
            time.sleep(0.08)
            release.set()
            for t in threads:
                t.join(timeout=3.0)

            self.assertEqual(len(results), 3)
            self.assertEqual(call_count, 1, "concurrent requests must coalesce via singleflight")
            self.assertTrue(all(st == 200 and json.loads(raw.decode("utf-8"))["ok"] for st, _, raw in results))

            # force=1 でキャッシュをバイパス
            st_force, _, raw_force = _http_request(self.port, "GET", "/api/obs/status?force=1")
            self.assertEqual(st_force, 200)
            self.assertFalse(json.loads(raw_force.decode("utf-8"))["cached"])
            self.assertEqual(call_count, 2)

            # save-config で obs_ws_port 更新するとキャッシュが無効化される
            st_save, _, _ = _http_request(
                self.port, "POST", "/api/twitch/save-config", body={"obs_ws_port": 4456}
            )
            self.assertEqual(st_save, 200)
            st_after, _, raw_after = _http_request(self.port, "GET", "/api/obs/status")
            self.assertEqual(st_after, 200)
            self.assertFalse(json.loads(raw_after.decode("utf-8"))["cached"])
            self.assertEqual(call_count, 3)

    def test_obs_status_corrupt_config_skips_obs_connection(self):
        with open(self.config_path, "w", encoding="utf-8") as f:
            f.write("{corrupt json")
        server_config._CONFIG_CACHE["key"] = None
        mock_cls = mock.MagicMock()
        with mock.patch.object(server_handler, "_OBS_WS_CLIENT_ENABLED", True), \
             mock.patch.object(server_handler, "_ObsWebSocketClient", mock_cls):
            st, _, raw = _http_request(self.port, "GET", "/api/obs/status")
            self.assertEqual(st, 200)
            data = json.loads(raw.decode("utf-8"))
            self.assertFalse(data["ok"])
            self.assertEqual(data["reason"], "config_corrupt")
            mock_cls.assert_not_called()

    def test_obs_status_invalidated_by_obs_test(self):
        call_count = 0

        class CountingObsClient:
            def __init__(self, **kwargs):
                nonlocal call_count
                call_count += 1

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get_scene_list(self):
                return {"scenes": []}

            def get_scene_item_list(self, scene_name):
                return {"sceneItems": []}

        with mock.patch.object(server_handler, "_OBS_WS_CLIENT_ENABLED", True), \
             mock.patch.object(server_handler, "_ObsWebSocketClient", CountingObsClient):
            st1, _, raw1 = _http_request(self.port, "GET", "/api/obs/status")
            self.assertEqual(st1, 200)
            self.assertFalse(json.loads(raw1.decode("utf-8"))["cached"])
            self.assertEqual(call_count, 1)

            st2, _, raw2 = _http_request(self.port, "GET", "/api/obs/status")
            self.assertEqual(st2, 200)
            self.assertTrue(json.loads(raw2.decode("utf-8"))["cached"])
            self.assertEqual(call_count, 1)

            st_test, _, _ = _http_request(
                self.port, "POST", "/api/obs/test", body={"obs_ws_port": 4455}
            )
            self.assertEqual(st_test, 200)
            count_after_test = call_count

            st3, _, raw3 = _http_request(self.port, "GET", "/api/obs/status")
            self.assertEqual(st3, 200)
            self.assertFalse(json.loads(raw3.decode("utf-8"))["cached"])
            self.assertEqual(call_count, count_after_test + 1)

    def test_obs_status_unavailable_returns_503(self):
        with mock.patch.object(server_handler, "_OBS_WS_CLIENT_ENABLED", False), \
             mock.patch.object(server_handler, "_ObsWebSocketClient", None):
            st, _, raw = _http_request(self.port, "GET", "/api/obs/status")
            self.assertEqual(st, 503)
            data = json.loads(raw.decode("utf-8"))
            self.assertFalse(data["ok"])
            self.assertEqual(data["reason"], "unavailable")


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

        # ウィザード完全廃止 (Issue #184)
        for removed_id in ('id="wizard-section"', 'id="btn-open-wizard"', 'id="btn-rerun-wizard"', 'id="wiz-obs-password"'):
            self.assertNotIn(removed_id, html, f"Removed wizard element still in HTML: {removed_id}")

        # 初回導線（はじめてガイド）・全体 OBS 接続状態・凡例
        for required_id in (
            'id="onboarding-guide"',
            'id="btn-toggle-guide"',
            'id="btn-guide-dismiss"',
            'id="obs-global-status"',
            'id="btn-obs-status-refresh"',
            'id="btn-obs-status-settings"',
            'id="common-obs-card"',
            'id="common-basic-card"',
        ):
            self.assertIn(required_id, html)

        # OBS パスワード欄は type="password" であること
        self.assertIn('id="common-obs-password" type="password"', html)
        # EndRoll の HTTP URL コピー導線が除去されていること (Issue #159)
        self.assertNotIn("obsUrl: '/EndRoll/index.html'", js)
        # ダッシュボードは「設定変更済み」表記（分母なし）とし、トグルスイッチ・有効/無効表現を持たないこと
        self.assertIn('id="configured-count-badge"', html)
        self.assertIn("設定変更済み: 0 件", html)
        self.assertNotIn("設定済み: 0 / 9", html)
        self.assertNotIn("有効: 0 / 9", html)
        self.assertNotIn("オン／オフ切替", html)
        self.assertNotIn("toggle-switch", js)
        self.assertNotIn("有効: ${", js)
        # 凡例の 3 バッジが常時表示されていること
        self.assertIn("OBS接続が必要", html)
        self.assertIn("外部連携が必要", html)
        self.assertIn("設定変更済み", html)
        # 共通設定タブ: streamer_name 互換注記
        self.assertIn("公開版の標準機能では現在未使用（将来の互換維持用）", html)
        # スタンプ演出の外部連携誤記載是正（登録不要側へ移動・Twitch 連携説明から除外）
        free_box = html.split("ext-scope-free", 1)[1].split("ext-scope-req", 1)[0]
        req_box = html.split("ext-scope-req", 1)[1].split("ext-card-twitch", 1)[0]
        twitch_card_head = html.split("ext-card-twitch", 1)[1].split("stage-row", 1)[0]
        self.assertIn("スタンプ演出", free_box)
        self.assertNotIn("スタンプ演出", req_box)
        self.assertNotIn("スタンプ演出", twitch_card_head)
        # 共通設定タブ下部の詳細設定リンクが別タブで開くこと
        for href in ("/CommentViewer/settings.html", "/PngTuber/settings.html", "/VoiceCommand/settings.html"):
            self.assertIn(f'href="{href}" target="_blank" rel="noopener"', html)

    def test_admin_endroll_card_and_wizard_show_local_file_guide_without_http_copy(self):
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node binary is not available in PATH")
        admin_js_path = os.path.join(REPO_ROOT, "Admin", "js", "admin.js")
        script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const jsPath = process.argv[1];
const code = fs.readFileSync(jsPath, 'utf8');

class FakeEl {
  constructor(tag, id = '') {
    this.tagName = String(tag || 'DIV').toUpperCase();
    this.id = id;
    this.className = '';
    this.textContent = '';
    this.title = '';
    this.href = '';
    this.type = '';
    this.value = '';
    this.checked = false;
    this.disabled = false;
    this.hidden = false;
    this.dataset = {};
    this.style = {};
    this.children = [];
    this._listeners = {};
    this._classes = new Set();
    this.classList = {
      add: (...cs) => cs.forEach((c) => this._classes.add(c)),
      remove: (...cs) => cs.forEach((c) => this._classes.delete(c)),
      toggle: (c, f) => {
        if (f === undefined) {
          if (this._classes.has(c)) { this._classes.delete(c); return false; }
          this._classes.add(c); return true;
        }
        if (f) { this._classes.add(c); return true; }
        this._classes.delete(c); return false;
      },
      contains: (c) => this._classes.has(c),
    };
  }
  set innerHTML(v) {
    if (v === '') this.children = [];
    this._innerHTML = v;
  }
  get innerHTML() { return this._innerHTML || ''; }
  appendChild(child) { this.children.push(child); return child; }
  setAttribute(k, v) { this._attrs = this._attrs || {}; this._attrs[k] = String(v); }
  getAttribute(k) { return (this._attrs && this._attrs[k]) || null; }
  removeAttribute(k) { if (this._attrs) delete this._attrs[k]; }
  addEventListener(ev, fn) {
    if (!this._listeners[ev]) this._listeners[ev] = [];
    this._listeners[ev].push(fn);
  }
  click() {
    (this._listeners.click || []).forEach((fn) => fn({ target: this, preventDefault() {} }));
  }
  querySelectorAll() { return []; }
  querySelector() { return null; }
}

function collectText(el) {
  let out = el.textContent || '';
  for (const ch of el.children || []) out += '\n' + collectText(ch);
  return out;
}

function findButtons(el) {
  let out = [];
  if (el.tagName === 'BUTTON') out.push(el);
  for (const ch of el.children || []) out = out.concat(findButtons(ch));
  return out;
}

const byId = {};
const document = {
  getElementById(id) {
    if (!byId[id]) byId[id] = new FakeEl('div', id);
    return byId[id];
  },
  createElement(tag) { return new FakeEl(tag); },
  querySelectorAll() { return []; },
  querySelector() { return null; },
  addEventListener() {},
  body: new FakeEl('body'),
};

const cfgResponse = {
  wizard_completed: false,
  enabled_widgets: { clock: true, end_roll: true },
  obs_ws_port: 4455,
  obs_password_configured: false,
  widget_styles: {},
  ticker_presets: [],
};

const fetchFn = async (url) => {
  if (String(url).startsWith('/api/config')) {
    return { ok: true, status: 200, json: async () => cfgResponse, text: async () => JSON.stringify(cfgResponse) };
  }
  return { ok: true, status: 200, json: async () => ({ ok: true }), text: async () => '{"ok":true}' };
};

const sandbox = {
  window: {
    location: { origin: 'http://localhost:8080', hostname: 'localhost', protocol: 'http:', port: '8080', hash: '' },
    addEventListener() {},
    open() {},
  },
  document,
  navigator: { clipboard: { writeText: async () => {} } },
  fetch: fetchFn,
  setTimeout,
  clearTimeout,
  BroadcastChannel: class { constructor() {} postMessage() {} close() {} },
  console,
};
sandbox.globalThis = sandbox;

(async () => {
  vm.runInNewContext(code, sandbox, { filename: jsPath });
  await new Promise((r) => setTimeout(r, 20));

  // 1. Dashboard cards: end_roll must show local file guide, NOT http://localhost:8080/EndRoll/index.html
  const grid = byId['widget-cards-grid'];
  assert.ok(grid && grid.children.length > 0, `dashboard cards should be rendered (status=${byId['server-status-badge'] && byId['server-status-badge'].textContent})`);
  const endRollCard = grid.children.find((c) => collectText(c).includes('エンドロール'));
  assert.ok(endRollCard, 'end_roll card should exist');
  const endRollCardText = collectText(endRollCard);
  assert.ok(endRollCardText.includes('templates/custom/EndRoll/'), 'end_roll card should mention OneComme 2-level path');
  assert.ok(endRollCardText.includes('ローカルファイル'), 'end_roll card should mention local file');
  assert.ok(!endRollCardText.includes('http://localhost:8080/EndRoll/index.html'), 'end_roll card must not show HTTP URL');
  assert.strictEqual(findButtons(endRollCard).filter((b) => b.textContent.includes('コピー')).length, 0, 'end_roll card must not have copy button');

  const clockCard = grid.children.find((c) => collectText(c).includes('時計'));
  assert.ok(clockCard, 'clock card should exist');
  assert.ok(collectText(clockCard).includes('http://localhost:8080/Clock/Date.html'), 'clock card should keep HTTP URL');

})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
        proc = subprocess.run(
            [node_bin, "-e", script, admin_js_path],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Admin EndRoll UI test failed:\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}",
        )

    def test_js_files_syntax_with_node_check(self):
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node binary is not available in PATH")
        js_files = (
            os.path.join(REPO_ROOT, "Admin", "js", "admin.js"),
            os.path.join(REPO_ROOT, "Admin", "js", "data-migration-core.js"),
            os.path.join(REPO_ROOT, "PngTuber", "js", "settings.js"),
            os.path.join(REPO_ROOT, "VoiceCommand", "js", "settings.js"),
            os.path.join(REPO_ROOT, "CommentViewer", "js", "settings.js"),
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


class TestWidgetStyleJsBehavior(unittest.TestCase):
    """shared/widget-style.js の Node ユニットテスト (T1/T3/T7)。"""

    @classmethod
    def setUpClass(cls):
        cls.node_bin = shutil.which("node")
        if not cls.node_bin:
            raise unittest.SkipTest("node binary is not available in PATH")
        cls.widget_style_path = os.path.join(REPO_ROOT, "shared", "widget-style.js")

    def _run_node_script(self, test_body):
        harness = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const jsPath = process.argv[1];
const code = fs.readFileSync(jsPath, 'utf8');

function createHarness(opts = {}) {
  const rootProps = {};
  const bodyClasses = new Set();
  const elementsById = {};
  const queryMap = opts.queryMap || {};
  const headChildren = [];
  const channels = [];

  const document = {
    documentElement: {
      style: {
        setProperty(k, v) { rootProps[k] = v; },
        getPropertyValue(k) { return rootProps[k] || ''; },
      },
    },
    body: {
      style: {},
      classList: {
        toggle(cls, force) {
          if (force === undefined) {
            if (bodyClasses.has(cls)) { bodyClasses.delete(cls); return false; }
            bodyClasses.add(cls); return true;
          }
          if (force) { bodyClasses.add(cls); return true; }
          bodyClasses.delete(cls); return false;
        },
        contains(cls) { return bodyClasses.has(cls); },
      },
    },
    head: {
      appendChild(el) {
        el.parentNode = this;
        headChildren.push(el);
        if (el.id) elementsById[el.id] = el;
      },
      removeChild(el) {
        const idx = headChildren.indexOf(el);
        if (idx >= 0) headChildren.splice(idx, 1);
        if (el.id && elementsById[el.id] === el) delete elementsById[el.id];
        el.parentNode = null;
      },
    },
    getElementById(id) {
      return elementsById[id] || (opts.elementsById && opts.elementsById[id]) || null;
    },
    querySelector(sel) {
      return queryMap[sel] || null;
    },
    createElement(tag) {
      return { tagName: tag.toUpperCase(), id: '', textContent: '', style: {}, parentNode: null };
    },
  };

  class FakeBroadcastChannel {
    constructor(name) {
      this.name = name;
      this.onmessage = null;
      this.closed = false;
      channels.push(this);
    }
    postMessage(data) {
      for (const ch of channels) {
        if (ch !== this && !ch.closed && ch.name === this.name && typeof ch.onmessage === 'function') {
          ch.onmessage({ data });
        }
      }
    }
    close() {
      this.closed = true;
    }
  }

  const sandbox = {
    window: {
      location: { protocol: opts.protocol || 'http:' },
      OBSWidgetsEnv: opts.env || undefined,
    },
    document,
    BroadcastChannel: FakeBroadcastChannel,
    fetch: opts.fetch || (() => Promise.reject(new Error('network down'))),
    setInterval: () => 1,
    clearInterval: () => {},
    console,
  };
  sandbox.globalThis = sandbox;

  vm.runInNewContext(code, sandbox, { filename: jsPath });
  return {
    api: sandbox.window.OBSWidgetStyle,
    rootProps,
    bodyStyle: document.body.style,
    bodyClasses,
    elementsById,
    headChildren,
    channels,
  };
}

(async () => {
  __TEST_BODY__
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
""".replace("__TEST_BODY__", test_body)
        proc = subprocess.run(
            [self.node_bin, "-e", harness, self.widget_style_path],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Node test failed:\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}",
        )

    def test_apply_widget_style_for_all_four_widgets(self):
        self._run_node_script(r"""
  // 1. clock
  {
    const h = createHarness();
    h.api.applyWidgetStyle('clock', {
      text_color: '#112233',
      accent_color: '#ABC',
      bg_color: '#000000',
      bg_opacity: 0.5,
      date_font_size: 24,
      time_font_size: 50,
      border_radius: 16,
      position: 'top-right',
      custom_css: '.clock-card { opacity: 0.9; }',
    });
    assert.strictEqual(h.rootProps['--text-color'], '#112233');
    assert.strictEqual(h.rootProps['--accent-color'], '#abc');
    assert.strictEqual(h.rootProps['--bg-color'], 'rgba(0, 0, 0, 0.5)');
    assert.strictEqual(h.rootProps['--date-font-size'], '24px');
    assert.strictEqual(h.rootProps['--time-font-size'], '50px');
    assert.strictEqual(h.rootProps['--border-radius'], '16px');
    assert.strictEqual(h.bodyStyle.alignItems, 'flex-start');
    assert.strictEqual(h.bodyStyle.justifyContent, 'flex-end');
    assert.strictEqual(h.elementsById['obs-widget-custom-css'].textContent, '.clock-card { opacity: 0.9; }');
  }

  // 2. ticker
  {
    const wrap = { style: {} };
    const badge = { style: {}, textContent: '' };
    let appliedCount = 0;
    const h = createHarness({
      elementsById: { 'ticker-wrap': wrap },
      queryMap: { '.ticker-badge': badge },
    });
    h.api.applyWidgetStyle('ticker', {
      text_color: '#ffffff',
      accent_color: '#06b6d4',
      bg_color: '#020617',
      bg_opacity: 0.85,
      font_size: 40,
      bar_height: 60,
      position: 'top',
      badge_text: 'LIVE',
    }, () => { appliedCount += 1; });
    assert.strictEqual(h.rootProps['--bar-background'], 'rgba(2, 6, 23, 0.85)');
    assert.strictEqual(h.rootProps['--font-size'], '40px');
    assert.strictEqual(h.rootProps['--bar-height'], '60px');
    assert.strictEqual(wrap.style.top, '0');
    assert.strictEqual(wrap.style.bottom, 'auto');
    assert.strictEqual(badge.textContent, 'LIVE');
    assert.strictEqual(badge.style.display, '');
    assert.strictEqual(appliedCount, 1);

    h.api.applyWidgetStyle('ticker', { badge_text: '   ', position: 'bottom' });
    assert.strictEqual(badge.style.display, 'none');
    assert.strictEqual(wrap.style.bottom, '0');
  }

  // 3. stamp_alert
  {
    const h = createHarness();
    h.api.applyWidgetStyle('stamp_alert', {
      stamp_size: 180,
      stop_left: 80,
      duration_sec: 8.5,
      shadow_opacity: 0.6,
      position: 'right',
    });
    assert.strictEqual(h.rootProps['--stamp-size'], '180px');
    assert.strictEqual(h.rootProps['--stop-left'], '80px');
    assert.strictEqual(h.rootProps['--stamp-duration'], '8.5s');
    assert.strictEqual(h.rootProps['--stamp-shadow'], 'drop-shadow(0 6px 14px rgba(0, 0, 0, 0.6))');
    assert.strictEqual(h.bodyClasses.has('stamp-pos-right'), true);
  }

  // 4. comment_viewer
  {
    let received = null;
    const h = createHarness();
    h.api.applyWidgetStyle('comment_viewer', {
      font_size: 20,
      text_color: '#f8fafc',
      accent_color: '#f59e0b',
      bg_color: '#1e1b4b',
      bg_opacity: 0.9,
    }, (s) => { received = s; });
    assert.strictEqual(h.rootProps['--cv-font-size'], '20px');
    assert.strictEqual(h.rootProps['--cv-text-color'], '#f8fafc');
    assert.strictEqual(h.rootProps['--cv-accent-color'], '#f59e0b');
    assert.strictEqual(h.rootProps['--cv-bg-color'], 'rgba(30, 27, 75, 0.9)');
    assert.strictEqual(received.accent_color, '#f59e0b');
  }
""")

    def test_sanitize_custom_css_repeated_calls_do_not_bypass(self):
        self._run_node_script(r"""
  const h = createHarness();
  const dangerousSamples = [
    "@import url('https://evil.example/a.css');",
    'body { background: url(https://evil.example/x.png); }',
    'body { width: expression(alert(1)); }',
    'a { color: javascript:alert(1); }',
    'a { color: vbscript:msgbox(1); }',
    'body { behavior: url(xss.htc); }',
    'body { -moz-binding: url(xss.xml#xss); }',
    'body {} </style><script>alert(1)</script>',
    '<script>alert(1)</script>',
  ];
  for (const sample of dangerousSamples) {
    assert.strictEqual(h.api.sanitizeCustomCss(sample), '', `1st call must reject: ${sample}`);
    assert.strictEqual(h.api.sanitizeCustomCss(sample), '', `2nd call must reject: ${sample}`);
    assert.strictEqual(h.api.sanitizeCustomCss(sample), '', `3rd call must reject: ${sample}`);
  }
  const safe = '.clock-card { letter-spacing: 0.05em; }';
  assert.strictEqual(h.api.sanitizeCustomCss(safe), safe);
  assert.strictEqual(h.api.sanitizeCustomCss('a'.repeat(5000)).length, 4000);
""")

    def test_init_widget_style_sync_fallback_when_server_unreachable(self):
        self._run_node_script(r"""
  // Network rejection fallback
  {
    const h = createHarness({
      fetch: () => Promise.reject(new Error('ECONNREFUSED')),
    });
    h.api.initWidgetStyleSync('clock', { pollMs: 0 });
    await new Promise((r) => setTimeout(r, 10));
    assert.deepStrictEqual(h.rootProps, {});
  }

  // HTTP 500 fallback
  {
    const h = createHarness({
      fetch: () => Promise.resolve({ ok: false, status: 500, json: async () => ({}) }),
    });
    h.api.initWidgetStyleSync('clock', { pollMs: 0 });
    await new Promise((r) => setTimeout(r, 10));
    assert.deepStrictEqual(h.rootProps, {});
  }

  // file:// without API_BASE does not call fetch
  {
    let fetchCalls = 0;
    const h = createHarness({
      protocol: 'file:',
      fetch: () => { fetchCalls += 1; return Promise.resolve({ ok: true, json: async () => ({}) }); },
    });
    h.api.initWidgetStyleSync('clock', { pollMs: 0 });
    await new Promise((r) => setTimeout(r, 10));
    assert.strictEqual(fetchCalls, 0);
    assert.deepStrictEqual(h.rootProps, {});
  }
""")

    def test_init_widget_style_sync_epoch_prevents_stale_fetch_overwrite(self):
        self._run_node_script(r"""
  let resolveFetch;
  const fetchPromise = new Promise((resolve) => { resolveFetch = resolve; });
  const h = createHarness({
    fetch: () => fetchPromise,
  });

  h.api.initWidgetStyleSync('clock', { pollMs: 0 });

  // While initial /api/config fetch is still in-flight, BroadcastChannel delivers a newer style
  h.api.broadcastStyleUpdate('clock', { text_color: '#22ff00', time_font_size: 64 });
  assert.strictEqual(h.rootProps['--text-color'], '#22ff00');
  assert.strictEqual(h.rootProps['--time-font-size'], '64px');

  // Now the older fetch resolves with stale style values
  resolveFetch({
    ok: true,
    json: async () => ({
      widget_styles: {
        clock: { text_color: '#111111', time_font_size: 20 },
      },
    }),
  });
  await new Promise((r) => setTimeout(r, 10));

  // Epoch guard must keep the newer BroadcastChannel values
  assert.strictEqual(h.rootProps['--text-color'], '#22ff00');
  assert.strictEqual(h.rootProps['--time-font-size'], '64px');
""")


class TestWizardConfigStateDetection(_AdminServerTestBase):
    """Issue #181: 初期セットアップウィザードの現在構成反映・異常系耐性テスト (T2/T3/T4/T7/T9)。"""

    def test_fresh_environment_all_unconfigured_and_read_only(self):
        st, _, raw = _http_request(self.port, "GET", "/api/config")
        self.assertEqual(st, 200)
        cfg = json.loads(raw.decode("utf-8"))

        self.assertEqual(cfg["config_status"]["status"], "missing")
        self.assertEqual(set(cfg["configured_widgets"].keys()), set(server_config.KNOWN_WIDGET_IDS))
        self.assertEqual(set(cfg["wizard_initial_enabled"].keys()), set(server_config.KNOWN_WIDGET_IDS))
        for wid in server_config.KNOWN_WIDGET_IDS:
            self.assertFalse(cfg["configured_widgets"][wid], f"{wid} should be unconfigured")
            self.assertFalse(cfg["wizard_initial_enabled"][wid], f"{wid} should be unchecked")
        # 読み取り専用検査で未存在ファイルを作成しないこと (T4)
        self.assertEqual(os.listdir(self._tmpdir.name), [])

    def test_existing_environment_without_enabled_widgets_reflects_actual_config(self):
        with open(self.config_path, "w", encoding="utf-8") as f:
            json.dump({
                "client_id": "cid-real",
                "access_token": "tok-real",
                "current_ticker": "配信開始しました",
                "widget_styles": {
                    "clock": {"preset": "neon"},
                    "stamp_alert": {"position": "right"},
                },
            }, f)
        with open(os.path.join(self._tmpdir.name, "pngtuber_config.json"), "w", encoding="utf-8") as f:
            json.dump({"open_threshold": 0.05}, f)
        with open(os.path.join(self._tmpdir.name, "voice_command_config.json"), "w", encoding="utf-8") as f:
            json.dump({"enabled": True}, f)

        st, _, raw = _http_request(self.port, "GET", "/api/config")
        self.assertEqual(st, 200)
        cfg = json.loads(raw.decode("utf-8"))

        expected_true = {"comment_viewer", "png_avatar", "voice_command", "clock", "ticker", "stamp_alert"}
        expected_false = {"screen_share_annotate", "midi_keyboard", "end_roll"}
        for wid in expected_true:
            self.assertTrue(cfg["configured_widgets"][wid], f"{wid} should be configured")
            self.assertTrue(cfg["wizard_initial_enabled"][wid], f"{wid} should be initially checked")
        for wid in expected_false:
            self.assertFalse(cfg["configured_widgets"][wid], f"{wid} should be unconfigured (T9)")
            self.assertFalse(cfg["wizard_initial_enabled"][wid], f"{wid} should be unchecked (T9)")

        # enabled_widgets を含まない別設定保存（api_token / obs_password 等）で
        # DEFAULT_ENABLED_WIDGETS が明示設定として固定化されないこと
        server_config.save_twitch_config({"obs_password": "pw-keep"})
        with open(self.config_path, "r", encoding="utf-8") as f:
            on_disk = json.load(f)
        self.assertNotIn("enabled_widgets", on_disk)
        self.assertEqual(server_config.get_explicit_enabled_widgets(), {})

    def test_explicit_enabled_widgets_respected_independently_from_configured_badge(self):
        with open(self.config_path, "w", encoding="utf-8") as f:
            json.dump({
                "enabled_widgets": {
                    "png_avatar": False,
                    "end_roll": True,
                    "screen_share_annotate": True,
                    "midi_keyboard": False,
                },
            }, f)
        with open(os.path.join(self._tmpdir.name, "pngtuber_config.json"), "w", encoding="utf-8") as f:
            json.dump({"open_threshold": 0.04}, f)

        st, _, raw = _http_request(self.port, "GET", "/api/config")
        self.assertEqual(st, 200)
        cfg = json.loads(raw.decode("utf-8"))

        # png_avatar: 設定済みバッジは True だが、明示オフを尊重してチェックは False
        self.assertTrue(cfg["configured_widgets"]["png_avatar"])
        self.assertFalse(cfg["wizard_initial_enabled"]["png_avatar"])
        # T9: サーバー側設定ファイルを持たない 3 機能は明示 enabled_widgets のみで判定
        self.assertTrue(cfg["configured_widgets"]["end_roll"])
        self.assertTrue(cfg["wizard_initial_enabled"]["end_roll"])
        self.assertTrue(cfg["configured_widgets"]["screen_share_annotate"])
        self.assertTrue(cfg["wizard_initial_enabled"]["screen_share_annotate"])
        self.assertFalse(cfg["configured_widgets"]["midi_keyboard"])
        self.assertFalse(cfg["wizard_initial_enabled"]["midi_keyboard"])

    def test_observability_boundaries_and_auxiliary_signals(self):
        # 1. Twitch 認証のみでは comment_viewer=True, stamp_alert=False (T9)
        with open(self.config_path, "w", encoding="utf-8") as f:
            json.dump({"client_id": "cid", "access_token": "tok"}, f)
        server_config._CONFIG_CACHE["key"] = None
        detected = server_config.detect_configured_widgets(
            server_config.load_twitch_config(),
            explicit_enabled_widgets=server_config.get_explicit_enabled_widgets(),
            data_dir=self._tmpdir.name,
        )
        self.assertTrue(detected["comment_viewer"])
        self.assertFalse(detected["stamp_alert"])

        # 2. プレースホルダ (YOUR_..., @your_channel) や pngtuber_config.example.json は未設定扱い (T3/T4)
        with open(self.config_path, "w", encoding="utf-8") as f:
            json.dump({
                "client_id": "YOUR_CLIENT_ID",
                "access_token": "YOUR_ACCESS_TOKEN",
                "channel_name": "YOUR_CHANNEL_NAME",
                "youtube_handle": "@your_channel",
                "pngtuber_source_name": "   ",
            }, f)
        with open(os.path.join(self._tmpdir.name, "pngtuber_config.example.json"), "w", encoding="utf-8") as f:
            json.dump({"open_threshold": 0.03}, f)
        server_config._CONFIG_CACHE["key"] = None
        detected_placeholder = server_config.detect_configured_widgets(
            server_config.load_twitch_config(),
            explicit_enabled_widgets=server_config.get_explicit_enabled_widgets(),
            data_dir=self._tmpdir.name,
        )
        for wid in server_config.KNOWN_WIDGET_IDS:
            self.assertFalse(detected_placeholder[wid], f"placeholder must not mark {wid} configured")

        # 3. comment_viewer_users.json と pngtuber_images/ のカスタム画像で検出されること
        with open(os.path.join(self._tmpdir.name, "comment_viewer_users.json"), "w", encoding="utf-8") as f:
            json.dump({"twitch:alice": {"call_name": "Alice"}}, f)
        img_dir = os.path.join(self._tmpdir.name, "pngtuber_images")
        os.makedirs(img_dir, exist_ok=True)
        with open(os.path.join(img_dir, "avatar.png"), "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n")
        detected_aux = server_config.detect_configured_widgets(
            server_config.load_twitch_config(),
            explicit_enabled_widgets=server_config.get_explicit_enabled_widgets(),
            data_dir=self._tmpdir.name,
        )
        self.assertTrue(detected_aux["comment_viewer"])
        self.assertTrue(detected_aux["png_avatar"])

    def test_corrupt_auxiliary_and_partial_invalid_types_fail_safely_without_side_effects(self):
        # 破損・非 UTF-8・ルート非オブジェクトの補助設定ファイル
        pt_path = os.path.join(self._tmpdir.name, "pngtuber_config.json")
        vc_path = os.path.join(self._tmpdir.name, "voice_command_config.json")
        users_path = os.path.join(self._tmpdir.name, "comment_viewer_users.json")
        with open(pt_path, "w", encoding="utf-8") as f:
            f.write("{invalid json")
        with open(vc_path, "wb") as f:
            f.write(b"\xff\xfe\xfd")
        with open(users_path, "w", encoding="utf-8") as f:
            f.write("[]")

        # 型不正混入の enabled_widgets (T3)
        with open(self.config_path, "w", encoding="utf-8") as f:
            json.dump({
                "enabled_widgets": {
                    "clock": "true",
                    "ticker": 1,
                    "png_avatar": None,
                    "end_roll": True,
                },
            }, f)

        st, _, raw = _http_request(self.port, "GET", "/api/config")
        self.assertEqual(st, 200)
        cfg = json.loads(raw.decode("utf-8"))
        self.assertFalse(cfg["configured_widgets"]["png_avatar"])
        self.assertFalse(cfg["configured_widgets"]["voice_command"])
        self.assertFalse(cfg["configured_widgets"]["comment_viewer"])
        self.assertFalse(cfg["wizard_initial_enabled"]["clock"])
        self.assertFalse(cfg["wizard_initial_enabled"]["ticker"])
        self.assertFalse(cfg["wizard_initial_enabled"]["png_avatar"])
        self.assertTrue(cfg["wizard_initial_enabled"]["end_roll"])

        # 補助ファイルが退避・削除・上書きされていないこと (T4/T7)
        with open(pt_path, "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), "{invalid json")
        with open(vc_path, "rb") as f:
            self.assertEqual(f.read(), b"\xff\xfe\xfd")
        with open(users_path, "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), "[]")

    def test_corrupt_twitch_config_returns_corrupt_status_and_blocks_save(self):
        corrupt_body = "{not-valid-json"
        with open(self.config_path, "w", encoding="utf-8") as f:
            f.write(corrupt_body)
        server_config._CONFIG_CACHE["key"] = None

        st, _, raw = _http_request(self.port, "GET", "/api/config")
        self.assertEqual(st, 200)
        cfg = json.loads(raw.decode("utf-8"))
        self.assertEqual(cfg["config_status"]["status"], "corrupt")

        st_save, _, _ = _http_request(
            self.port,
            "POST",
            "/api/twitch/save-config",
            body={"wizard_completed": True},
        )
        self.assertEqual(st_save, 409)
        with open(self.config_path, "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), corrupt_body)

    def test_default_production_constants_path_smoke(self):
        # デフォルト引数・本番定数参照の経路を検証 (T7)
        with mock.patch.object(server_config, "CONFIG_FILE", server_config._DEFAULT_CONFIG_FILE):
            server_config._CONFIG_CACHE["key"] = None
            res = server_config.detect_configured_widgets()
            self.assertEqual(set(res.keys()), set(server_config.KNOWN_WIDGET_IDS))
            for wid, val in res.items():
                self.assertIsInstance(val, bool, f"{wid} must be bool")

    def test_env_local_path_isolation_and_non_utf8_fallback(self):
        # 1. ENV_LOCAL_JS_FILE が存在しても、分離された data_dir (resolved_base=None) では参照しない
        polluted_env = os.path.join(self._tmpdir.name, "polluted-env.local.js")
        with open(polluted_env, "w", encoding="utf-8") as f:
            f.write("window.OBS_WIDGET_ENV = { PNGTUBER_SOURCE_NAME: 'PollutedPng' };\n")
        with mock.patch.object(server_config, "ENV_LOCAL_JS_FILE", polluted_env):
            detected_isolated = server_config.detect_configured_widgets(
                {},
                explicit_enabled_widgets={},
                data_dir=self._tmpdir.name,
            )
            self.assertFalse(detected_isolated["png_avatar"])

        # 2. base_dir 配下の shared/env-config.local.js は正常に検出される
        base_dir = os.path.join(self._tmpdir.name, "base_ok")
        shared_dir = os.path.join(base_dir, "shared")
        os.makedirs(shared_dir, exist_ok=True)
        env_ok = os.path.join(shared_dir, "env-config.local.js")
        with open(env_ok, "w", encoding="utf-8") as f:
            f.write("window.OBS_WIDGET_ENV = { PNGTUBER_SOURCE_NAME: 'RealPngSource' };\n")
        detected_base = server_config.detect_configured_widgets(
            {},
            explicit_enabled_widgets={},
            data_dir=self._tmpdir.name,
            base_dir=base_dir,
        )
        self.assertTrue(detected_base["png_avatar"])

        # 3. 非 UTF-8 破損の shared/env-config.local.js でも例外を落とさず安全にフォールバック (T4)
        base_corrupt = os.path.join(self._tmpdir.name, "base_corrupt")
        shared_corrupt = os.path.join(base_corrupt, "shared")
        os.makedirs(shared_corrupt, exist_ok=True)
        env_corrupt = os.path.join(shared_corrupt, "env-config.local.js")
        with open(env_corrupt, "wb") as f:
            f.write(b"\xff\xfe\xfd\x80\x81")
        obs_names = server_config.read_env_local_obs_names(env_file=env_corrupt)
        self.assertEqual(obs_names.get("pngtuber_source_name"), "")
        detected_corrupt = server_config.detect_configured_widgets(
            {},
            explicit_enabled_widgets={},
            data_dir=self._tmpdir.name,
            base_dir=base_corrupt,
        )
        self.assertFalse(detected_corrupt["png_avatar"])

        # GET /api/config 経路でも非 UTF-8 env-config.local.js で 500 にならないこと
        corrupt_cfg_path = os.path.join(base_corrupt, "twitch_config.json")
        with mock.patch.object(server_config, "BASE_DIR", base_corrupt), \
             mock.patch.object(server_config, "DATA_DIR", base_corrupt), \
             mock.patch.object(server_config, "_DEFAULT_CONFIG_FILE", corrupt_cfg_path), \
             mock.patch.object(server_config, "CONFIG_FILE", corrupt_cfg_path):
            server_config._CONFIG_CACHE["key"] = None
            st, _, raw = _http_request(self.port, "GET", "/api/config")
            self.assertEqual(st, 200)
            cfg = json.loads(raw.decode("utf-8"))
            self.assertFalse(cfg["configured_widgets"]["png_avatar"])

    def test_viewer_settings_and_widget_styles_invalid_types_not_marked_configured(self):
        # T3: 不正型混入で設定済みと誤判定しないこと
        bad_cfg = {
            "viewer_settings": {
                "tts_enabled": "true",
                "voicevox_url": 12345,
                "speaker_id": None,
                "tts_speed": "invalid",
                "tts_volume": True,
                "read_username": 1,
                "max_comments": float("nan"),
                "hide_emote_only": "true",
            },
            "widget_styles": {
                "clock": {
                    "preset": 999,
                    "bg_opacity": None,
                    "time_font_size": "large",
                },
                "stamp_alert": {
                    "duration_sec": True,
                    "position": None,
                },
            },
        }
        detected_bad = server_config.detect_configured_widgets(
            bad_cfg,
            explicit_enabled_widgets={},
            data_dir=self._tmpdir.name,
        )
        self.assertFalse(detected_bad["comment_viewer"])
        self.assertFalse(detected_bad["clock"])
        self.assertFalse(detected_bad["stamp_alert"])

        # 正常型の変更は引き続き設定済みとして検出されること
        good_cfg = {
            "viewer_settings": {"speaker_id": 13},
            "widget_styles": {
                "clock": {"preset": "neon"},
                "stamp_alert": {"position": "right"},
            },
        }
        detected_good = server_config.detect_configured_widgets(
            good_cfg,
            explicit_enabled_widgets={},
            data_dir=self._tmpdir.name,
        )
        self.assertTrue(detected_good["comment_viewer"])
        self.assertTrue(detected_good["clock"])
        self.assertTrue(detected_good["stamp_alert"])

        # hide_emote_only は False(既定) で未変更、True のみ設定済みと判定されること
        self.assertFalse(server_config._viewer_settings_modified({"hide_emote_only": False}))
        self.assertFalse(server_config._viewer_settings_modified({"hide_emote_only": "true"}))
        self.assertTrue(server_config._viewer_settings_modified({"hide_emote_only": True}))


class TestAdminDashboardJsBehavior(unittest.TestCase):
    """Admin/js/admin.js のダッシュボード直行・初回導線・OBS状態・同期挙動の Node VM テスト (Issue #184)。"""

    @classmethod
    def setUpClass(cls):
        cls.node_bin = shutil.which("node")
        if not cls.node_bin:
            raise unittest.SkipTest("node binary is not available in PATH")
        cls.admin_js_path = os.path.join(REPO_ROOT, "Admin", "js", "admin.js")

    def _run_admin_script(self, test_body):
        harness = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const jsPath = process.argv[1];
const code = fs.readFileSync(jsPath, 'utf8');

class FakeEl {
  constructor(tag, id = '') {
    this.tagName = String(tag || 'div').toUpperCase();
    this.id = id;
    this.className = '';
    this.textContent = '';
    this.value = '';
    this.type = '';
    this.href = '';
    this.target = '';
    this.rel = '';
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
        if (f === undefined) {
          if (clsSet.has(c)) { clsSet.delete(c); return false; }
          clsSet.add(c); return true;
        }
        if (f) clsSet.add(c); else clsSet.delete(c);
        return Boolean(f);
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
  focus() { this._focused = true; }
  scrollIntoView() { this._scrolled = true; }
}

function collectText(el) {
  if (!el) return '';
  let out = el.textContent || '';
  for (const ch of (el.children || [])) out += ' ' + collectText(ch);
  return out;
}

function findByClass(el, cls, acc = []) {
  if (!el) return acc;
  if (String(el.className || '').split(/\s+/).includes(cls)) acc.push(el);
  for (const ch of (el.children || [])) findByClass(ch, cls, acc);
  return acc;
}

function findLinks(el, acc = []) {
  if (!el) return acc;
  if (el.tagName === 'A') acc.push(el);
  for (const ch of (el.children || [])) findLinks(ch, acc);
  return acc;
}

function makeSandbox(fetchFn, opts = {}) {
  const byId = {};
  function ensure(id, tag = 'div') {
    if (!byId[id]) byId[id] = new FakeEl(tag, id);
    return byId[id];
  }
  [
    'toast-banner', 'server-status-badge', 'config-error-banner', 'config-error-detail',
    'link-controller', 'btn-toggle-token', 'token-panel', 'api-token-input', 'btn-save-token',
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

  const tabNames = ['dashboard', 'integrations', 'styles', 'ticker', 'common'];
  const tabBtns = tabNames.map((name) => {
    const b = new FakeEl('button', 'tab-btn-' + name);
    b.dataset.tab = name;
    return b;
  });
  const tabPanes = tabNames.map((name) => {
    const p = ensure('tab-' + name, 'section');
    p.hidden = name !== 'dashboard';
    return p;
  });

  const docListeners = {};
  const winListeners = {};
  const bcInstances = {};
  class FakeBroadcastChannel {
    constructor(name) {
      this.name = name;
      this.onmessage = null;
      if (!bcInstances[name]) bcInstances[name] = [];
      bcInstances[name].push(this);
    }
    postMessage(msg) {
      for (const inst of (bcInstances[this.name] || [])) {
        if (inst !== this && typeof inst.onmessage === 'function') inst.onmessage({ data: msg });
      }
    }
    close() {}
  }

  const document = {
    hidden: false,
    activeElement: null,
    body: new FakeEl('body'),
    createElement: (tag) => new FakeEl(tag),
    createTextNode: (text) => ({ tagName: '#text', textContent: text, children: [] }),
    getElementById: (id) => byId[id] || null,
    querySelector: (sel) => {
      const m = /^\[data-widget-id="([^"]+)"\]$/.exec(sel);
      if (m) {
        return (byId['widget-cards-grid'].children || []).find((c) => c.dataset && c.dataset.widgetId === m[1]) || null;
      }
      return null;
    },
    querySelectorAll: (sel) => {
      if (sel === '.tab-btn') return tabBtns;
      if (sel === '.tab-pane') return tabPanes;
      return [];
    },
    addEventListener: (t, fn) => {
      if (!docListeners[t]) docListeners[t] = [];
      docListeners[t].push(fn);
    },
    execCommand: () => true,
  };

  const copied = [];
  const windowObj = {
    location: { origin: 'http://localhost:8080', hostname: 'localhost', port: '8080', hash: opts.hash || '' },
    document,
    open: () => {},
    addEventListener: (t, fn) => {
      if (!winListeners[t]) winListeners[t] = [];
      winListeners[t].push(fn);
    },
    setWidgetApiToken: (v) => { windowObj._appliedToken = v; },
  };

  function emitWin(type) {
    for (const fn of (winListeners[type] || [])) fn();
  }
  function emitDoc(type) {
    for (const fn of (docListeners[type] || [])) fn();
  }
  function emitBc(name, data = {}) {
    for (const inst of (bcInstances[name] || [])) {
      if (typeof inst.onmessage === 'function') inst.onmessage({ data });
    }
  }

  const sb = {
    window: windowObj,
    document,
    navigator: { clipboard: { writeText: async (t) => { copied.push(t); } } },
    fetch: fetchFn,
    setTimeout,
    clearTimeout,
    BroadcastChannel: FakeBroadcastChannel,
    console,
    byId,
    copied,
    windowObj,
    emitWin,
    emitDoc,
    emitBc,
  };
  sb.globalThis = sb;
  return sb;
}

const flush = () => new Promise((r) => setTimeout(r, 15));

function defaultCfg(overrides = {}) {
  return Object.assign({
    status: 'ok',
    config_status: { status: 'ok' },
    wizard_completed: false,
    configured_widgets: {
      clock: false, ticker: false, png_avatar: false, voice_command: false,
      screen_share_annotate: false, midi_keyboard: false, comment_viewer: false,
      stamp_alert: false, end_roll: false,
    },
    widget_styles: {},
    obs_ws_port: 4455,
    obs_password_configured: false,
    streamer_name: '',
    channel_name: '',
    youtube_handle: '',
    current_ticker: '',
    ticker_speed: 80,
    controller_enabled: false,
    server_port: 8080,
  }, overrides);
}
"""
        full_script = harness + "\n(async () => {\n" + test_body + "\n})().catch((err) => { console.error(err); process.exit(1); });\n"
        proc = subprocess.run(
            [self.node_bin, "-e", full_script, self.admin_js_path],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Admin dashboard JS test failed:\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}",
        )

    def test_onboarding_guide_auto_expand_conditions(self):
        self._run_admin_script(r"""
// Case 1: !wizard_completed && configuredCount === 0 -> expanded
const sb1 = makeSandbox(async (url) => {
  if (url.startsWith('/api/obs/status')) return { ok: true, status: 200, json: async () => ({ ok: true, reason: 'ok', port: 4455 }) };
  if (url.startsWith('/api/youtube/live/status')) return { ok: true, status: 200, json: async () => ({}) };
  return { ok: true, status: 200, json: async () => defaultCfg({ wizard_completed: false }) };
});
vm.runInNewContext(code, sb1, { filename: jsPath });
await flush();
assert.strictEqual(sb1.byId['onboarding-guide'].hidden, false, 'fresh env should expand onboarding guide');
assert.strictEqual(sb1.byId['guide-clock-url'].textContent, 'http://localhost:8080/Clock/Date.html');
assert.strictEqual(sb1.byId['guide-ticker-url'].textContent, 'http://localhost:8080/Ticker/info.html');
sb1.byId['btn-guide-copy-clock'].click();
sb1.byId['btn-guide-copy-ticker'].click();
assert.ok(sb1.copied.includes('http://localhost:8080/Clock/Date.html'));
assert.ok(sb1.copied.includes('http://localhost:8080/Ticker/info.html'));
sb1.byId['btn-guide-open-ticker'].click();
assert.strictEqual(sb1.byId['tab-ticker'].hidden, false, 'guide link should open ticker tab');

// Case 2: configuredCount > 0 -> collapsed even when wizard_completed is false
const sb2 = makeSandbox(async (url) => {
  if (url.startsWith('/api/obs/status')) return { ok: true, status: 200, json: async () => ({ ok: true, reason: 'ok', port: 4455 }) };
  if (url.startsWith('/api/youtube/live/status')) return { ok: true, status: 200, json: async () => ({}) };
  return { ok: true, status: 200, json: async () => defaultCfg({
    wizard_completed: false,
    configured_widgets: { clock: true },
  }) };
});
vm.runInNewContext(code, sb2, { filename: jsPath });
await flush();
assert.strictEqual(sb2.byId['onboarding-guide'].hidden, true, 'existing env with configured widgets should keep guide hidden');

// Case 3: wizard_completed === true && configuredCount === 0 -> collapsed
const sb3 = makeSandbox(async (url) => {
  if (url.startsWith('/api/obs/status')) return { ok: true, status: 200, json: async () => ({ ok: true, reason: 'ok', port: 4455 }) };
  if (url.startsWith('/api/youtube/live/status')) return { ok: true, status: 200, json: async () => ({}) };
  return { ok: true, status: 200, json: async () => defaultCfg({
    wizard_completed: true,
    configured_widgets: {},
  }) };
});
vm.runInNewContext(code, sb3, { filename: jsPath });
await flush();
assert.strictEqual(sb3.byId['onboarding-guide'].hidden, true, 'wizard_completed=true with zero configured widgets must keep guide hidden');
""")

    def test_guide_dismiss_saves_only_wizard_completed_and_falls_back_on_error(self):
        self._run_admin_script(r"""
const saves = [];
let failSave = false;
const sb = makeSandbox(async (url, opts) => {
  if (url === '/api/twitch/save-config') {
    saves.push(JSON.parse(opts.body));
    if (failSave) return { ok: false, status: 500, json: async () => ({ error: 'save failed' }) };
    return { ok: true, status: 200, json: async () => ({ status: 'saved' }) };
  }
  if (url.startsWith('/api/obs/status')) return { ok: true, status: 200, json: async () => ({ ok: true, reason: 'ok', port: 4455 }) };
  if (url.startsWith('/api/youtube/live/status')) return { ok: true, status: 200, json: async () => ({}) };
  return { ok: true, status: 200, json: async () => defaultCfg({ wizard_completed: false }) };
});
vm.runInNewContext(code, sb, { filename: jsPath });
await flush();
assert.strictEqual(sb.byId['onboarding-guide'].hidden, false);

sb.byId['btn-guide-dismiss'].click();
await flush();
assert.strictEqual(saves.length, 1);
assert.deepStrictEqual(saves[0], { wizard_completed: true }, 'dismiss must send ONLY wizard_completed: true');
assert.strictEqual(sb.byId['onboarding-guide'].hidden, true);

// Re-open via toggle button, then simulate save failure -> still closes in session memory
sb.byId['btn-toggle-guide'].click();
assert.strictEqual(sb.byId['onboarding-guide'].hidden, false);
failSave = true;
sb.byId['btn-guide-dismiss'].click();
await flush();
assert.strictEqual(sb.byId['onboarding-guide'].hidden, true, 'dismiss must still close panel in memory on save error');
""")

    def test_card_badges_count_optional_notes_and_stamp_alert_fix(self):
        self._run_admin_script(r"""
const sb = makeSandbox(async (url) => {
  if (url.startsWith('/api/obs/status')) return { ok: true, status: 200, json: async () => ({ ok: true, reason: 'ok', port: 4455 }) };
  if (url.startsWith('/api/youtube/live/status')) return { ok: true, status: 200, json: async () => ({}) };
  return { ok: true, status: 200, json: async () => defaultCfg({
    configured_widgets: { clock: true, stamp_alert: true },
  }) };
});
vm.runInNewContext(code, sb, { filename: jsPath });
await flush();

assert.strictEqual(sb.byId['configured-count-badge'].textContent, '設定変更済み: 2 件');
const cards = sb.byId['widget-cards-grid'].children;
assert.strictEqual(cards.length, 9);

const obsRequiredIds = cards.filter((c) => findByClass(c, 'badge-obs').length > 0).map((c) => c.dataset.widgetId).sort();
assert.deepStrictEqual(obsRequiredIds, ['midi_keyboard', 'png_avatar', 'screen_share_annotate', 'voice_command']);

const extRequiredIds = cards.filter((c) => findByClass(c, 'badge-ext').length > 0).map((c) => c.dataset.widgetId).sort();
assert.deepStrictEqual(extRequiredIds, ['comment_viewer', 'end_roll']);

const freeBadges = cards.filter((c) => findByClass(c, 'badge-free').length > 0 || collectText(c).includes('登録不要'));
const freeBadgeEls = cards.filter((c) => findByClass(c, 'badge-free').length > 0);
assert.strictEqual(freeBadgeEls.length, 0, 'badge-free must be removed');
assert.ok(freeBadges.every((c) => c.dataset.widgetId === 'stamp_alert'), 'only stamp_alert description may mention 開発者登録不要');

const cvCard = cards.find((c) => c.dataset.widgetId === 'comment_viewer');
assert.ok(collectText(cvCard).includes('多言語自動切り替え'), 'comment_viewer must show optional OBS note');
const tickerCard = cards.find((c) => c.dataset.widgetId === 'ticker');
assert.ok(collectText(tickerCard).includes('シーン連動'), 'ticker must show optional OBS note');
const voiceCard = cards.find((c) => c.dataset.widgetId === 'voice_command');
assert.ok(collectText(voiceCard).includes('ブラウザソース不要'), 'voice_command must show no browser source label');
""")

    def test_global_obs_status_states_refresh_and_epoch_guard(self):
        self._run_admin_script(r"""
let obsHandler = async () => ({ ok: true, status: 200, json: async () => ({ ok: true, reason: 'ok', port: 4455 }) });
const obsUrls = [];
const sb = makeSandbox(async (url, opts) => {
  if (url === '/api/obs/test') return { ok: true, status: 200, json: async () => ({ ok: true, scenes: [] }) };
  if (url === '/api/twitch/save-config') return { ok: true, status: 200, json: async () => ({ status: 'saved' }) };
  if (url.startsWith('/api/obs/status')) {
    obsUrls.push(url);
    return obsHandler(url);
  }
  if (url.startsWith('/api/youtube/live/status')) return { ok: true, status: 200, json: async () => ({}) };
  return { ok: true, status: 200, json: async () => defaultCfg() };
});
vm.runInNewContext(code, sb, { filename: jsPath });
await flush();
assert.ok(sb.byId['obs-status-badge'].textContent.includes('OBS 接続済み'));

// auth_failed
obsHandler = async () => ({ ok: true, status: 200, json: async () => ({ ok: false, reason: 'auth_failed', message: 'pw mismatch' }) });
sb.byId['btn-obs-status-refresh'].click();
await flush();
assert.strictEqual(obsUrls[obsUrls.length - 1], '/api/obs/status?force=1');
assert.ok(sb.byId['obs-status-badge'].textContent.includes('パスワード不一致'));

// not_running
obsHandler = async () => ({ ok: true, status: 200, json: async () => ({ ok: false, reason: 'not_running', message: 'not running' }) });
sb.byId['btn-obs-status-refresh'].click();
await flush();
assert.ok(sb.byId['obs-status-badge'].textContent.includes('疎通できません'));

// timeout / protocol_error
obsHandler = async () => ({ ok: true, status: 200, json: async () => ({ ok: false, reason: 'timeout', message: 'timeout' }) });
sb.byId['btn-obs-status-refresh'].click();
await flush();
assert.ok(sb.byId['obs-status-badge'].textContent.includes('ポート競合'));

// 403 token required
obsHandler = async () => ({ ok: false, status: 403, json: async () => ({ error: 'Forbidden' }) });
sb.byId['btn-obs-status-refresh'].click();
await flush();
assert.ok(sb.byId['obs-status-badge'].textContent.includes('API トークンが必要'));
assert.strictEqual(sb.byId['token-panel'].hidden, false);

// LAN token apply triggers ?force=1
obsHandler = async () => ({ ok: true, status: 200, json: async () => ({ ok: true, reason: 'ok', port: 4455 }) });
const lenBeforeToken = obsUrls.length;
sb.byId['api-token-input'].value = 'my-lan-token';
sb.byId['btn-save-token'].click();
await flush();
assert.ok(obsUrls.length > lenBeforeToken);
assert.strictEqual(obsUrls[obsUrls.length - 1], '/api/obs/status?force=1');
assert.strictEqual(sb.windowObj._appliedToken, 'my-lan-token');

// #btn-common-obs-test triggers ?force=1
const lenBeforeTest = obsUrls.length;
sb.byId['common-obs-port'].value = '4455';
sb.byId['btn-common-obs-test'].click();
await flush();
assert.ok(obsUrls.length > lenBeforeTest);
assert.strictEqual(obsUrls[obsUrls.length - 1], '/api/obs/status?force=1');

// #btn-common-obs-save triggers ?force=1
const lenBeforeObsSave = obsUrls.length;
sb.byId['common-obs-port'].value = '4455';
sb.byId['btn-common-obs-save'].click();
await flush();
assert.ok(obsUrls.length > lenBeforeObsSave);
assert.strictEqual(obsUrls[obsUrls.length - 1], '/api/obs/status?force=1');

// epoch guard: slow first response must not overwrite newer response
let resolveSlow;
let callIdx = 0;
obsHandler = () => {
  callIdx += 1;
  if (callIdx === 1) {
    return new Promise((resolve) => { resolveSlow = resolve; });
  }
  return Promise.resolve({ ok: true, status: 200, json: async () => ({ ok: true, reason: 'ok', port: 4456 }) });
};
sb.byId['btn-obs-status-refresh'].click();
sb.byId['btn-obs-status-refresh'].click();
await flush();
assert.ok(sb.byId['obs-status-badge'].textContent.includes('4456'));
resolveSlow({ ok: true, status: 200, json: async () => ({ ok: false, reason: 'auth_failed', message: 'stale' }) });
await flush();
assert.ok(sb.byId['obs-status-badge'].textContent.includes('4456'), 'stale OBS status response must be discarded');

// Server unavailable state display
const sbDown = makeSandbox(async () => {
  throw new Error('ECONNREFUSED');
});
vm.runInNewContext(code, sbDown, { filename: jsPath });
await flush();
assert.ok(sbDown.byId['obs-status-badge'].textContent.includes('サーバー未接続のため確認不可'));
assert.strictEqual(sbDown.byId['server-status-badge'].textContent, '未接続');
""")

    def test_dashboard_config_sync_triggers_and_epoch_guard(self):
        self._run_admin_script(r"""
let configured = { clock: false };
let configStatus = { status: 'ok' };
let slowResolve = null;
const sb = makeSandbox(async (url, opts) => {
  if (url === '/api/twitch/save-config') {
    return { ok: true, status: 200, json: async () => ({ status: 'saved' }) };
  }
  if (url.startsWith('/api/obs/status')) {
    return { ok: true, status: 200, json: async () => ({ ok: true, reason: 'ok', port: 4455 }) };
  }
  if (url.startsWith('/api/youtube/live/status')) return { ok: true, status: 200, json: async () => ({}) };
  if (slowResolve === 'ARM') {
    return new Promise((resolve) => { slowResolve = resolve; });
  }
  return { ok: true, status: 200, json: async () => defaultCfg({
    config_status: configStatus,
    configured_widgets: { ...configured },
    streamer_name: 'server-name',
  }) };
});
vm.runInNewContext(code, sb, { filename: jsPath });
await flush();
assert.strictEqual(sb.byId['configured-count-badge'].textContent, '設定変更済み: 0 件');

// Unsaved edits must NOT be overwritten by dashboard resync
sb.byId['common-streamer-name'].value = 'unsaved-streamer';
sb.byId['ext-twitch-client-id'].value = 'unsaved-client-id';

// Save ticker -> triggers immediate refresh
configured = { clock: true, ticker: true };
sb.byId['ticker-text-input'].value = 'hello';
sb.byId['btn-ticker-apply'].click();
await flush();
assert.strictEqual(sb.byId['configured-count-badge'].textContent, '設定変更済み: 2 件');
assert.strictEqual(sb.byId['common-streamer-name'].value, 'unsaved-streamer', 'resync must not overwrite unsaved common input');
assert.strictEqual(sb.byId['ext-twitch-client-id'].value, 'unsaved-client-id', 'resync must not overwrite unsaved integration input');

// Save style -> triggers immediate refresh
configured = { clock: true, ticker: true, png_avatar: true };
sb.byId['btn-style-save'].click();
await flush();
assert.strictEqual(sb.byId['configured-count-badge'].textContent, '設定変更済み: 3 件');

// BroadcastChannel obs_widgets_config_sync_v1
configured = { clock: true, ticker: true, png_avatar: true, voice_command: true };
sb.emitBc('obs_widgets_config_sync_v1', { type: 'config_updated' });
await flush();
assert.strictEqual(sb.byId['configured-count-badge'].textContent, '設定変更済み: 4 件');

// OAuth BroadcastChannel
configured = { clock: true, ticker: true, png_avatar: true, voice_command: true, comment_viewer: true };
sb.emitBc('obs_widgets_twitch_auth_v1', {});
await flush();
assert.strictEqual(sb.byId['configured-count-badge'].textContent, '設定変更済み: 5 件');

// Save common -> triggers immediate refresh
configured = { clock: true, ticker: true, png_avatar: true, voice_command: true, comment_viewer: true, end_roll: true };
sb.byId['common-channel-name'].value = 'new-channel';
sb.byId['btn-common-save'].click();
await flush();
assert.strictEqual(sb.byId['configured-count-badge'].textContent, '設定変更済み: 6 件');
assert.strictEqual(sb.byId['common-streamer-name'].value, 'unsaved-streamer');

// focus + visibilitychange + epoch guard
slowResolve = 'ARM';
sb.emitWin('focus');
const stale = slowResolve;
slowResolve = null;
configured = { clock: true, ticker: true, png_avatar: true, comment_viewer: true, stamp_alert: true };
sb.document.hidden = false;
sb.emitDoc('visibilitychange');
await flush();
assert.strictEqual(sb.byId['configured-count-badge'].textContent, '設定変更済み: 5 件');
stale({ ok: true, status: 200, json: async () => defaultCfg({ configured_widgets: {} }) });
await flush();
assert.strictEqual(sb.byId['configured-count-badge'].textContent, '設定変更済み: 5 件', 'stale dashboard refresh must be ignored');

// Low #1: corrupt -> repaired -> single focus event updates both banner AND OBS status immediately
configStatus = { status: 'corrupt', error: 'broken' };
sb.emitWin('focus');
await flush();
assert.strictEqual(sb.byId['config-error-banner'].hidden, false);
assert.ok(sb.byId['obs-status-badge'].textContent.includes('設定破損'));

configStatus = { status: 'ok' };
sb.emitWin('focus');
await flush();
assert.strictEqual(sb.byId['config-error-banner'].hidden, true);
assert.ok(sb.byId['obs-status-badge'].textContent.includes('OBS 接続済み'), 'OBS status must recover on the very first focus after corrupt repair');
""")

    def test_common_dirty_save_and_corrupt_blocks_all_tab_saves(self):
        self._run_admin_script(r"""
// Part 1: Normal common tab dirty save (unchanged -> skip, changed-only, empty password omitted, OBS force refresh)
const normalSaves = [];
const obsUrls = [];
const sbNormal = makeSandbox(async (url, opts) => {
  if (url === '/api/twitch/save-config') {
    normalSaves.push(JSON.parse(opts.body));
    return { ok: true, status: 200, json: async () => ({ status: 'saved' }) };
  }
  if (url.startsWith('/api/obs/status')) {
    obsUrls.push(url);
    return { ok: true, status: 200, json: async () => ({ ok: true, reason: 'ok', port: 4455 }) };
  }
  if (url.startsWith('/api/youtube/live/status')) return { ok: true, status: 200, json: async () => ({}) };
  return { ok: true, status: 200, json: async () => defaultCfg({
    obs_ws_port: 4455,
    obs_password_configured: true,
    streamer_name: 'Alice',
    channel_name: 'alice_ch',
    youtube_handle: '@alice',
  }) };
});
vm.runInNewContext(code, sbNormal, { filename: jsPath });
await flush();

// Unchanged -> no save sent
sbNormal.byId['btn-common-save'].click();
await flush();
assert.strictEqual(normalSaves.length, 0, 'unchanged common form must not send save request');

// Change only channel_name, leave obs_password empty -> only channel_name sent, no obs_password
sbNormal.byId['common-channel-name'].value = 'alice_new';
sbNormal.byId['common-obs-password'].value = '';
sbNormal.byId['btn-common-save'].click();
await flush();
assert.strictEqual(normalSaves.length, 1);
assert.deepStrictEqual(normalSaves[0], { channel_name: 'alice_new' });
assert.strictEqual('obs_password' in normalSaves[0], false);

// Change obs_ws_port via #btn-common-save -> sends port only & calls /api/obs/status?force=1
const obsBeforeCommonSave = obsUrls.length;
sbNormal.byId['common-obs-port'].value = '4460';
sbNormal.byId['common-obs-password'].value = '';
sbNormal.byId['btn-common-save'].click();
await flush();
assert.strictEqual(normalSaves.length, 2);
assert.deepStrictEqual(normalSaves[1], { obs_ws_port: 4460 });
assert.ok(obsUrls.length > obsBeforeCommonSave);
assert.strictEqual(obsUrls[obsUrls.length - 1], '/api/obs/status?force=1');

// #btn-common-obs-save with empty password -> omits obs_password & calls /api/obs/status?force=1
const obsBeforeObsSave = obsUrls.length;
sbNormal.byId['common-obs-port'].value = '4461';
sbNormal.byId['common-obs-password'].value = '';
sbNormal.byId['btn-common-obs-save'].click();
await flush();
assert.strictEqual(normalSaves.length, 3);
assert.deepStrictEqual(normalSaves[2], { obs_ws_port: 4461 });
assert.ok(obsUrls.length > obsBeforeObsSave);
assert.strictEqual(obsUrls[obsUrls.length - 1], '/api/obs/status?force=1');

// Part 2: Corrupt config blocks ALL tab saves (including ext-twitch, ext-tc, ext-yt-json, ticker preset display)
const corruptSaves = [];
const sbCorrupt = makeSandbox(async (url, opts) => {
  if (url === '/api/twitch/save-config' || url === '/api/youtube/live/client-secret') {
    corruptSaves.push({ url, body: JSON.parse(opts.body) });
    return { ok: true, status: 200, json: async () => ({ status: 'saved' }) };
  }
  if (url.startsWith('/api/obs/status')) return { ok: true, status: 200, json: async () => ({ ok: true, reason: 'ok', port: 4455 }) };
  if (url.startsWith('/api/youtube/live/status')) return { ok: true, status: 200, json: async () => ({}) };
  return { ok: true, status: 200, json: async () => defaultCfg({
    config_status: { status: 'corrupt', error: 'bad json' },
    obs_password_configured: true,
    ticker_presets: [{ label: '挨拶', msg: 'こんにちは' }],
  }) };
});
vm.runInNewContext(code, sbCorrupt, { filename: jsPath });
await flush();
assert.strictEqual(sbCorrupt.byId['config-error-banner'].hidden, false);
assert.ok(sbCorrupt.byId['obs-status-badge'].textContent.includes('設定破損'));

sbCorrupt.byId['btn-style-save'].click();
sbCorrupt.byId['btn-ticker-apply'].click();
sbCorrupt.byId['btn-ticker-save-presets'].click();
const presetUseBtn = findByClass(sbCorrupt.byId['ticker-presets-list'], 'btn-secondary')[0];
assert.ok(presetUseBtn, 'ticker preset display button should exist');
presetUseBtn.click();
sbCorrupt.byId['btn-common-obs-save'].click();
sbCorrupt.byId['common-obs-media-keyboard-bgm'].value = 'CustomBGM';
sbCorrupt.byId['btn-common-obs-names-save'].click();
sbCorrupt.byId['common-channel-name'].value = 'chan';
sbCorrupt.byId['btn-common-save'].click();
sbCorrupt.byId['ext-twitch-client-id'].value = 'tw-id';
sbCorrupt.byId['btn-ext-twitch-save'].click();
sbCorrupt.byId['ext-tc-client-id'].value = 'tc-id';
sbCorrupt.byId['btn-ext-tc-save'].click();
sbCorrupt.byId['btn-ext-yt-save-json'].click();
sbCorrupt.byId['ext-yt-client-id'].value = 'cid';
sbCorrupt.byId['btn-ext-yt-save-manual'].click();
sbCorrupt.byId['btn-guide-dismiss'].click();
await flush();
assert.strictEqual(corruptSaves.length, 0, 'corrupt config must block all tab saves');
assert.strictEqual(sbCorrupt.byId['onboarding-guide'].hidden, true, 'dismiss must hide guide in session when corrupt');

// Part 3: Initial load failure blocks saves, and focus recovery performs FULL re-init before unblocking (High fix)
let serverDown = true;
const downSaves = [];
const sbRecover = makeSandbox(async (url, opts) => {
  if (url === '/api/twitch/save-config') {
    downSaves.push(JSON.parse(opts.body));
    return { ok: true, status: 200, json: async () => ({ status: 'saved' }) };
  }
  if (serverDown) throw new Error('ECONNREFUSED');
  if (url.startsWith('/api/obs/status')) return { ok: true, status: 200, json: async () => ({ ok: true, reason: 'ok', port: 4466 }) };
  if (url.startsWith('/api/youtube/live/status')) return { ok: true, status: 200, json: async () => ({}) };
  return { ok: true, status: 200, json: async () => defaultCfg({
    obs_ws_port: 4466,
    streamer_name: 'RecoveredUser',
    channel_name: 'recovered_ch',
    configured_widgets: { clock: true },
  }) };
});
vm.runInNewContext(code, sbRecover, { filename: jsPath });
await flush();
assert.ok(sbRecover.byId['obs-status-badge'].textContent.includes('サーバー未接続のため確認不可'));
sbRecover.byId['btn-style-save'].click();
sbRecover.byId['btn-common-obs-save'].click();
await flush();
assert.strictEqual(downSaves.length, 0, 'server unavailable must block saves');

// Server comes back -> focus triggers full loadInitialConfig()
serverDown = false;
sbRecover.emitWin('focus');
await flush();
assert.strictEqual(sbRecover.byId['server-status-badge'].textContent, '接続中');
assert.strictEqual(sbRecover.byId['common-obs-port'].value, '4466', 'recovery must populate obs port');
assert.strictEqual(sbRecover.byId['common-streamer-name'].value, 'RecoveredUser', 'recovery must populate streamer name');
assert.ok(sbRecover.byId['obs-status-badge'].textContent.includes('OBS 接続済み'), 'recovery must restore OBS status badge');
assert.strictEqual(sbRecover.byId['configured-count-badge'].textContent, '設定変更済み: 1 件');

// Part 4: Initial corrupt load -> repair on disk -> focus recovery performs FULL re-init (Medium fix)
let stillCorrupt = true;
const corruptRecoverSaves = [];
const sbCorruptRecover = makeSandbox(async (url, opts) => {
  if (url === '/api/twitch/save-config') {
    corruptRecoverSaves.push(JSON.parse(opts.body));
    return { ok: true, status: 200, json: async () => ({ status: 'saved' }) };
  }
  if (url.startsWith('/api/obs/status')) {
    return { ok: true, status: 200, json: async () => ({ ok: true, reason: 'ok', port: 4477 }) };
  }
  if (url.startsWith('/api/youtube/live/status')) return { ok: true, status: 200, json: async () => ({}) };
  if (stillCorrupt) {
    return { ok: true, status: 200, json: async () => defaultCfg({
      config_status: { status: 'corrupt', error: 'broken json' },
      obs_ws_port: 4455,
      streamer_name: '',
      channel_name: '',
      widget_styles: {},
      ticker_presets: [],
    }) };
  }
  return { ok: true, status: 200, json: async () => defaultCfg({
    config_status: { status: 'ok' },
    obs_ws_port: 4477,
    streamer_name: 'RepairedStreamer',
    channel_name: 'repaired_ch',
    current_ticker: 'Repaired Ticker',
    ticker_speed: 95,
    widget_styles: { clock: { accent: '#123456' } },
    ticker_presets: [{ label: '復旧', msg: '復旧メッセージ' }],
    configured_widgets: { clock: true, ticker: true },
  }) };
});
vm.runInNewContext(code, sbCorruptRecover, { filename: jsPath });
await flush();
assert.strictEqual(sbCorruptRecover.byId['config-error-banner'].hidden, false);
assert.ok(sbCorruptRecover.byId['obs-status-badge'].textContent.includes('設定破損'));
assert.strictEqual(sbCorruptRecover.byId['common-obs-port'].value, '4455');
sbCorruptRecover.byId['btn-common-obs-save'].click();
await flush();
assert.strictEqual(corruptRecoverSaves.length, 0, 'corrupt initial state must block saves');

// Repair file -> focus triggers full loadInitialConfig()
stillCorrupt = false;
sbCorruptRecover.emitWin('focus');
await flush();
assert.strictEqual(sbCorruptRecover.byId['config-error-banner'].hidden, true, 'banner must hide after repair');
assert.strictEqual(sbCorruptRecover.byId['common-obs-port'].value, '4477', 'repaired obs port must be restored');
assert.strictEqual(sbCorruptRecover.byId['common-streamer-name'].value, 'RepairedStreamer', 'repaired streamer name must be restored');
assert.strictEqual(sbCorruptRecover.byId['common-channel-name'].value, 'repaired_ch', 'repaired channel name must be restored');
assert.strictEqual(sbCorruptRecover.byId['ticker-text-input'].value, 'Repaired Ticker', 'repaired ticker text must be restored');
assert.strictEqual(sbCorruptRecover.byId['ticker-speed-range'].value, '95', 'repaired ticker speed must be restored');
assert.strictEqual(sbCorruptRecover.byId['configured-count-badge'].textContent, '設定変更済み: 2 件');
assert.ok(sbCorruptRecover.byId['obs-status-badge'].textContent.includes('OBS 接続済み'), 'OBS status must recover after repair');
// Unchanged common save after repair must NOT overwrite repaired settings
sbCorruptRecover.byId['btn-common-save'].click();
await flush();
assert.strictEqual(corruptRecoverSaves.length, 0, 'unchanged common form after repair must not send save request');
""")

    def test_external_links_open_in_new_tab_and_hash_tabs_work(self):
        self._run_admin_script(r"""
const sb = makeSandbox(async (url) => {
  if (url.startsWith('/api/obs/status')) return { ok: true, status: 200, json: async () => ({ ok: true, reason: 'ok', port: 4455 }) };
  if (url.startsWith('/api/youtube/live/status')) return { ok: true, status: 200, json: async () => ({}) };
  return { ok: true, status: 200, json: async () => defaultCfg() };
}, { hash: '#common' });
vm.runInNewContext(code, sb, { filename: jsPath });
await flush();
assert.strictEqual(sb.byId['tab-common'].hidden, false, '#common hash should activate common tab');
const links = findLinks(sb.byId['widget-cards-grid']);
assert.ok(links.length >= 6, 'dashboard should have detail page links');
for (const a of links) {
  assert.strictEqual(a.target, '_blank', 'detail link must open in new tab: ' + a.href);
  assert.strictEqual(a.rel, 'noopener', 'detail link must set rel=noopener: ' + a.href);
}
sb.windowObj.location.hash = '#integrations';
sb.emitWin('hashchange');
assert.strictEqual(sb.byId['tab-integrations'].hidden, false, '#integrations hash should activate integrations tab');
""")

    def test_common_obs_names_and_hub_toggle_removed(self):
        html_path = os.path.join(REPO_ROOT, "Admin", "index.html")
        with open(html_path, "r", encoding="utf-8") as f:
            html = f.read()
        for dom_id in (
            "common-obs-names-card",
            "common-obs-audio-desktop",
            "common-obs-media-keyboard-bgm",
            "common-kb-bgm-fade-out-ms",
            "common-kb-bgm-fade-in-ms",
            "btn-common-obs-names-save",
        ):
            self.assertIn(f'id="{dom_id}"', html)
        for removed_id in (
            "common-obs-media-bgm",
            "common-obs-filter-bgm-fade-in",
            "common-obs-filter-bgm-fade-out",
            "common-obs-hub-enabled",
        ):
            self.assertNotIn(f'id="{removed_id}"', html)
        self.assertNotIn("?obs_hub=0", html)

        self._run_admin_script(r"""
// Part 1: Normal load, diff save, empty reset, Private key preservation (Issue #202)
const saves = [];
const sb = makeSandbox(async (url, opts) => {
  if (url === '/api/twitch/save-config') {
    saves.push(JSON.parse(opts.body));
    return { ok: true, status: 200, json: async () => ({ status: 'saved' }) };
  }
  if (url.startsWith('/api/obs/status')) return { ok: true, status: 200, json: async () => ({ ok: true, reason: 'ok', port: 4455 }) };
  if (url.startsWith('/api/youtube/live/status')) return { ok: true, status: 200, json: async () => ({}) };
  return { ok: true, status: 200, json: async () => defaultCfg({
    obs_ws_port: 4455,
    obs_audio_sources: { desktop: 'MyDesktop', keyboardVisualizer: 'KeepKB' },
    obs_media_sources: { bgm: 'PrivateBGM', keyboardBgm: 'MyKeyboardBGM', intro: 'KeepIntro' },
    obs_filter_names: { bgmFadeIn: 'KeepIn', bgmFadeOut: 'KeepOut', introMove: 'KeepMove' },
  }) };
});
vm.runInNewContext(code, sb, { filename: jsPath });
await flush();

assert.strictEqual(sb.byId['common-obs-audio-desktop'].value, 'MyDesktop');
assert.strictEqual(sb.byId['common-obs-media-keyboard-bgm'].value, 'MyKeyboardBGM');
assert.strictEqual(sb.byId['common-kb-bgm-fade-out-ms'].value, '1200');
assert.strictEqual(sb.byId['common-kb-bgm-fade-in-ms'].value, '1200');

// Unchanged obs names & fade durations -> no POST
sb.byId['btn-common-obs-names-save'].click();
await flush();
assert.strictEqual(saves.length, 0, 'unchanged obs names must not send save request');

// Update keyboardBgm (with whitespace) & fade durations -> single atomic POST (ST-4, never sends bgm / obs_filter_names)
sb.byId['common-obs-media-keyboard-bgm'].value = '  鍵盤BGM  ';
sb.byId['common-kb-bgm-fade-out-ms'].value = '400';
sb.byId['common-kb-bgm-fade-in-ms'].value = '2500';
sb.byId['btn-common-obs-names-save'].click();
await flush();
assert.strictEqual(saves.length, 1);
assert.deepStrictEqual(saves[0], {
  obs_audio_sources: { desktop: 'MyDesktop' },
  obs_media_sources: { keyboardBgm: '鍵盤BGM' },
  keyboard_bgm_fade_out_ms: 400,
  keyboard_bgm_fade_in_ms: 2500,
});
assert.strictEqual('obs_filter_names' in saves[0], false);
assert.strictEqual('bgm' in saves[0].obs_media_sources, false);
assert.strictEqual(sb.byId['btn-common-obs-names-save'].disabled, false);

// Clear keyboardBgm and fade inputs -> keyboardBgm="", fade durations reset to default 1200
sb.byId['common-obs-media-keyboard-bgm'].value = '';
sb.byId['common-kb-bgm-fade-out-ms'].value = '';
sb.byId['common-kb-bgm-fade-in-ms'].value = '';
sb.byId['btn-common-obs-names-save'].click();
await flush();
assert.strictEqual(saves.length, 2);
assert.deepStrictEqual(saves[1], {
  obs_audio_sources: { desktop: 'MyDesktop' },
  obs_media_sources: { keyboardBgm: '' },
  keyboard_bgm_fade_out_ms: 1200,
  keyboard_bgm_fade_in_ms: 1200,
});
assert.strictEqual(sb.byId['common-kb-bgm-fade-out-ms'].value, '1200');
assert.strictEqual(sb.byId['common-kb-bgm-fade-in-ms'].value, '1200');

// Invalid fade input (negative / out-of-range / non-integer) -> blocked on client without POST
sb.byId['common-kb-bgm-fade-out-ms'].value = '-1';
sb.byId['btn-common-obs-names-save'].click();
await flush();
assert.strictEqual(saves.length, 2, 'negative fade out must not send save request');
sb.byId['common-kb-bgm-fade-out-ms'].value = '10001';
sb.byId['btn-common-obs-names-save'].click();
await flush();
assert.strictEqual(saves.length, 2, 'out-of-range fade out must not send save request');
sb.byId['common-kb-bgm-fade-out-ms'].value = '1200';
sb.byId['common-kb-bgm-fade-in-ms'].value = '12.5';
sb.byId['btn-common-obs-names-save'].click();
await flush();
assert.strictEqual(saves.length, 2, 'non-integer fade in must not send save request');
sb.byId['common-kb-bgm-fade-in-ms'].value = '1200';

// Unchanged after save -> no POST
sb.byId['btn-common-obs-names-save'].click();
await flush();
assert.strictEqual(saves.length, 2);

// #btn-common-obs-save does not send obs_hub_enabled
sb.byId['btn-common-obs-save'].click();
await flush();
assert.strictEqual(saves.length, 3);
assert.deepStrictEqual(saves[2], { obs_ws_port: 4455 });

// Part 1b: Legacy obs_media_sources.bgm present without keyboardBgm -> input stays empty (no fallback)
const sbNoFallback = makeSandbox(async (url) => {
  if (url.startsWith('/api/obs/status')) return { ok: true, status: 200, json: async () => ({ ok: true, reason: 'ok', port: 4455 }) };
  if (url.startsWith('/api/youtube/live/status')) return { ok: true, status: 200, json: async () => ({}) };
  return { ok: true, status: 200, json: async () => defaultCfg({
    obs_media_sources: { bgm: 'LegacyPrivateBGM' },
  }) };
});
vm.runInNewContext(code, sbNoFallback, { filename: jsPath });
await flush();
assert.strictEqual(sbNoFallback.byId['common-obs-media-keyboard-bgm'].value, '');

// Part 1c: Save failure must re-enable #btn-common-obs-names-save (ST-3)
const sbFail = makeSandbox(async (url) => {
  if (url === '/api/twitch/save-config') {
    return { ok: false, status: 500, json: async () => ({ error: 'disk error' }) };
  }
  if (url.startsWith('/api/obs/status')) return { ok: true, status: 200, json: async () => ({ ok: true, reason: 'ok', port: 4455 }) };
  if (url.startsWith('/api/youtube/live/status')) return { ok: true, status: 200, json: async () => ({}) };
  return { ok: true, status: 200, json: async () => defaultCfg({}) };
});
vm.runInNewContext(code, sbFail, { filename: jsPath });
await flush();
sbFail.byId['common-obs-media-keyboard-bgm'].value = 'FailBGM';
sbFail.byId['btn-common-obs-names-save'].click();
await flush();
assert.strictEqual(sbFail.byId['btn-common-obs-names-save'].disabled, false, 'save failure must not leave button disabled');

// Part 2: LAN unauthenticated (obs_* maps omitted/undefined) must not throw and defaults to empty strings
const sbLan = makeSandbox(async (url) => {
  if (url.startsWith('/api/obs/status')) return { ok: true, status: 200, json: async () => ({ ok: true, reason: 'ok', port: 4455 }) };
  if (url.startsWith('/api/youtube/live/status')) return { ok: true, status: 200, json: async () => ({}) };
  return { ok: true, status: 200, json: async () => ({
    config_status: { status: 'ok' },
    obs_ws_port: 4455,
  }) };
});
vm.runInNewContext(code, sbLan, { filename: jsPath });
await flush();
assert.strictEqual(sbLan.byId['common-obs-audio-desktop'].value, '');
assert.strictEqual(sbLan.byId['common-obs-media-keyboard-bgm'].value, '');

// Part 3: Server unavailable blocks #btn-common-obs-names-save; focus recovery restores values
let down = true;
const recSaves = [];
const sbRec = makeSandbox(async (url, opts) => {
  if (url === '/api/twitch/save-config') {
    recSaves.push(JSON.parse(opts.body));
    return { ok: true, status: 200, json: async () => ({ status: 'saved' }) };
  }
  if (down) throw new Error('ECONNREFUSED');
  if (url.startsWith('/api/obs/status')) return { ok: true, status: 200, json: async () => ({ ok: true, reason: 'ok', port: 4455 }) };
  if (url.startsWith('/api/youtube/live/status')) return { ok: true, status: 200, json: async () => ({}) };
  return { ok: true, status: 200, json: async () => defaultCfg({
    obs_audio_sources: { desktop: 'RecDesktop' },
    obs_media_sources: { keyboardBgm: 'RecKeyboardBGM', bgm: 'RecPrivateBGM' },
  }) };
});
vm.runInNewContext(code, sbRec, { filename: jsPath });
await flush();
sbRec.byId['common-obs-media-keyboard-bgm'].value = 'ShouldBlock';
sbRec.byId['btn-common-obs-names-save'].click();
await flush();
assert.strictEqual(recSaves.length, 0, 'server unavailable must block obs names save');
down = false;
sbRec.emitWin('focus');
await flush();
assert.strictEqual(sbRec.byId['common-obs-audio-desktop'].value, 'RecDesktop');
assert.strictEqual(sbRec.byId['common-obs-media-keyboard-bgm'].value, 'RecKeyboardBGM');
""")


    def test_lan_unauth_token_apply_resyncs_config_and_prevents_overwrite(self):
        self._run_admin_script(r"""
const extraIds = [
  'ticker-scene-slot-starting', 'ticker-scene-slots-live',
  'ticker-scene-slot-intermission', 'ticker-scene-slot-ending',
  'btn-ticker-save-scene-map', 'btn-ticker-add-live',
  'btn-ticker-fetch-scenes', 'ticker-scene-dup-warning',
  'ticker-live-current-text', 'ticker-live-current-speed',
];
const fullCfg = defaultCfg({
  obs_ws_port: 4455,
  obs_password_configured: true,
  twitcasting_client_id: 'tc_real_client_id',
  twitcasting_has_client_credentials: true,
  obs_audio_sources: { desktop: 'カスタムデスクトップ音声' },
  obs_media_sources: { keyboardBgm: 'カスタム鍵盤BGM', bgm: 'PrivateBGM_Keep' },
  obs_filter_names: { bgmFadeIn: 'FadeIn_Keep' },
  keyboard_bgm_fade_out_ms: 800,
  keyboard_bgm_fade_in_ms: 1500,
  obs_scene_names: {
    starting: '開幕待機',
    liveMain: '本編ゲーム',
    liveChat: '雑談枠',
    live3: '作業枠',
    live4: 'コラボ枠',
    live5: '',
    intermission: 'トイレ休憩',
    ending: 'エンディング',
  },
  ticker_presets: [
    { label: '開始', msg: '開始MSG' },
    { label: '本編', msg: '本編MSG' },
    { label: '雑談', msg: '雑談MSG' },
    { label: '終了', msg: '終了MSG' },
  ],
  ticker_scene_map: {
    starting: 0,
    live: [1, 2, 1, 3],
    intermission: 2,
    ending: 3,
  },
});
const unauthCfg = defaultCfg({
  obs_ws_port: 4455,
  obs_password_configured: true,
  twitcasting_client_id: '',
  twitcasting_has_client_credentials: true,
  keyboard_bgm_fade_out_ms: 800,
  keyboard_bgm_fade_in_ms: 1500,
  ticker_presets: fullCfg.ticker_presets,
});
// Unauthenticated GET /api/config omits obs_* and ticker_scene_map keys completely
delete unauthCfg.obs_scene_names;
delete unauthCfg.obs_media_sources;
delete unauthCfg.obs_filter_names;
delete unauthCfg.obs_audio_sources;
delete unauthCfg.ticker_scene_map;

const saves = [];
const obsUrls = [];
let configFetches = 0;
const sb = makeSandbox(async (url, opts) => {
  if (url === '/api/twitch/save-config') {
    saves.push(JSON.parse(opts.body));
    return { ok: true, status: 200, json: async () => ({ status: 'saved' }) };
  }
  if (url.startsWith('/api/obs/status')) {
    obsUrls.push(url);
    const authed = sb.windowObj._appliedToken === 'valid-lan-token';
    if (!authed) return { ok: false, status: 403, json: async () => ({ error: 'Forbidden' }) };
    return { ok: true, status: 200, json: async () => ({ ok: true, reason: 'ok', port: 4455 }) };
  }
  if (url.startsWith('/api/youtube/live/status')) return { ok: true, status: 200, json: async () => ({}) };
  configFetches += 1;
  const authed = sb.windowObj._appliedToken === 'valid-lan-token';
  return { ok: true, status: 200, json: async () => JSON.parse(JSON.stringify(authed ? fullCfg : unauthCfg)) };
}, { hash: '#integrations' });
for (const id of extraIds) {
  if (!sb.byId[id]) sb.byId[id] = new FakeEl('div', id);
}
vm.runInNewContext(code, sb, { filename: jsPath });
await flush();

// Initial unauthenticated load gets masked/omitted config and opens #integrations hash tab
assert.strictEqual(sb.byId['tab-integrations'].hidden, false);
assert.strictEqual(sb.byId['common-obs-audio-desktop'].value, '');
assert.strictEqual(sb.byId['common-obs-media-keyboard-bgm'].value, '');
assert.strictEqual(sb.byId['ext-tc-client-id'].value, '');
assert.strictEqual(sb.byId['ticker-scene-slots-live'].children.length, 2);

// Switch away from #integrations to ticker tab, and type unsaved drafts
const tickerTabBtn = sb.document.querySelectorAll('.tab-btn').find((b) => b.dataset.tab === 'ticker');
tickerTabBtn.click();
assert.strictEqual(sb.byId['tab-ticker'].hidden, false);
assert.strictEqual(sb.byId['tab-integrations'].hidden, true);

sb.byId['ticker-text-input'].value = 'unsaved ticker draft';
sb.byId['ticker-text-input'].dispatch('input');
sb.byId['ticker-speed-range'].value = '120';
sb.byId['ticker-speed-range'].dispatch('input');
sb.byId['ext-twitch-client-id'].value = 'unsaved-tw-cid';
sb.byId['ext-twitch-client-id'].dispatch('input');

const fetchesBeforeToken = configFetches;
const obsBeforeToken = obsUrls.length;
sb.byId['api-token-input'].value = 'valid-lan-token';
sb.byId['btn-save-token'].click();
await flush();

// Re-synced authenticated config, single force OBS status refresh, toast wording preserved, no forced tab switch
assert.strictEqual(configFetches, fetchesBeforeToken + 1, 'token apply must re-fetch /api/config');
assert.strictEqual(obsUrls.length, obsBeforeToken + 1, 'refreshObsStatus must fire exactly once (no double-fire)');
assert.strictEqual(obsUrls[obsUrls.length - 1], '/api/obs/status?force=1');
assert.strictEqual(sb.byId['toast-banner'].textContent, 'API トークンを適用しました');
assert.strictEqual(sb.byId['btn-save-token'].disabled, false);
assert.strictEqual(sb.byId['tab-ticker'].hidden, false, 'resync must not force-switch back to URL hash tab');
assert.strictEqual(sb.byId['tab-integrations'].hidden, true);

// Unsaved drafts preserved while unedited masked field (#ext-tc-client-id) is re-synced
assert.strictEqual(sb.byId['ticker-text-input'].value, 'unsaved ticker draft');
assert.strictEqual(sb.byId['ticker-speed-range'].value, '120');
assert.strictEqual(sb.byId['ext-twitch-client-id'].value, 'unsaved-tw-cid');
assert.strictEqual(sb.byId['ext-tc-client-id'].value, 'tc_real_client_id');

// Authenticated OBS sources and ticker scene map restored into DOM & state
assert.strictEqual(sb.byId['common-obs-audio-desktop'].value, 'カスタムデスクトップ音声');
assert.strictEqual(sb.byId['common-obs-media-keyboard-bgm'].value, 'カスタム鍵盤BGM');
assert.strictEqual(sb.byId['common-kb-bgm-fade-out-ms'].value, '800');
assert.strictEqual(sb.byId['common-kb-bgm-fade-in-ms'].value, '1500');
assert.strictEqual(sb.byId['ticker-scene-slots-live'].children.length, 4);

// Save ticker presets & scene map WITHOUT reloading -> existing 8 scene names and map preserved
sb.byId['btn-ticker-save-presets'].click();
await flush();
assert.strictEqual(saves.length, 1);
assert.deepStrictEqual(saves[0].obs_scene_names, fullCfg.obs_scene_names);
assert.deepStrictEqual(saves[0].ticker_scene_map, fullCfg.ticker_scene_map);

sb.byId['btn-ticker-save-scene-map'].click();
await flush();
assert.strictEqual(saves.length, 2);
assert.deepStrictEqual(saves[1].obs_scene_names, fullCfg.obs_scene_names);
assert.deepStrictEqual(saves[1].ticker_scene_map, fullCfg.ticker_scene_map);

// Change only BGM fade out in common tab and save WITHOUT reloading -> desktop & keyboardBgm preserved
sb.byId['common-kb-bgm-fade-out-ms'].value = '500';
sb.byId['btn-common-obs-names-save'].click();
await flush();
assert.strictEqual(saves.length, 3);
assert.deepStrictEqual(saves[2], {
  obs_audio_sources: { desktop: 'カスタムデスクトップ音声' },
  obs_media_sources: { keyboardBgm: 'カスタム鍵盤BGM' },
  keyboard_bgm_fade_out_ms: 500,
  keyboard_bgm_fade_in_ms: 1500,
});
""")

    def test_token_apply_resync_epoch_guard_and_failure_blocks_save(self):
        self._run_admin_script(r"""
const extraIds = [
  'ticker-scene-slot-starting', 'ticker-scene-slots-live',
  'ticker-scene-slot-intermission', 'ticker-scene-slot-ending',
  'btn-ticker-save-scene-map', 'btn-ticker-add-live',
  'btn-ticker-fetch-scenes', 'ticker-scene-dup-warning',
];
const authedCfg = defaultCfg({
  twitcasting_client_id: 'FreshTC',
  obs_audio_sources: { desktop: 'FreshDesktop' },
  obs_media_sources: { keyboardBgm: 'FreshKB' },
  obs_scene_names: {
    starting: 'AuthStart', liveMain: 'AuthLive1', liveChat: 'AuthLive2',
    live3: 'AuthLive3', live4: '', live5: '', intermission: 'AuthBreak', ending: 'AuthEnd',
  },
  ticker_scene_map: { starting: 0, live: [1, 1, 2], intermission: 2, ending: 3 },
});
const maskedCfg = defaultCfg({ twitcasting_client_id: '' });
delete maskedCfg.obs_scene_names;
delete maskedCfg.obs_audio_sources;
delete maskedCfg.obs_media_sources;
delete maskedCfg.ticker_scene_map;

// Part A: Stale unauthenticated response arriving AFTER authenticated resync must be discarded (ST-3)
let resolveStaleUnauth;
let callNum = 0;
const savesA = [];
const sbA = makeSandbox(async (url, opts) => {
  if (url === '/api/twitch/save-config') {
    savesA.push(JSON.parse(opts.body));
    return { ok: true, status: 200, json: async () => ({ status: 'saved' }) };
  }
  if (url.startsWith('/api/obs/status')) return { ok: true, status: 200, json: async () => ({ ok: true, reason: 'ok', port: 4455 }) };
  if (url.startsWith('/api/youtube/live/status')) return { ok: true, status: 200, json: async () => ({}) };
  callNum += 1;
  if (callNum === 1) {
    return new Promise((resolve) => { resolveStaleUnauth = resolve; });
  }
  return { ok: true, status: 200, json: async () => JSON.parse(JSON.stringify(authedCfg)) };
});
for (const id of extraIds) {
  if (!sbA.byId[id]) sbA.byId[id] = new FakeEl('div', id);
}
vm.runInNewContext(code, sbA, { filename: jsPath });
await flush();
sbA.byId['api-token-input'].value = 'tok-ok';
sbA.byId['btn-save-token'].click();
await flush();
assert.strictEqual(sbA.byId['common-obs-audio-desktop'].value, 'FreshDesktop');
assert.strictEqual(sbA.byId['ext-tc-client-id'].value, 'FreshTC');

resolveStaleUnauth({ ok: true, status: 200, json: async () => maskedCfg });
await flush();
assert.strictEqual(sbA.byId['common-obs-audio-desktop'].value, 'FreshDesktop', 'stale unauth response must be ignored');
assert.strictEqual(sbA.byId['common-obs-media-keyboard-bgm'].value, 'FreshKB');
assert.strictEqual(sbA.byId['ext-tc-client-id'].value, 'FreshTC');
sbA.byId['btn-ticker-save-presets'].click();
await flush();
assert.deepStrictEqual(savesA[0].obs_scene_names, authedCfg.obs_scene_names);
assert.deepStrictEqual(savesA[0].ticker_scene_map, authedCfg.ticker_scene_map);

// Part B: Stale failure arriving AFTER authenticated resync must be discarded (ST-3)
let rejectStaleFail;
let callNumB = 0;
const savesB = [];
const sbB = makeSandbox(async (url, opts) => {
  if (url === '/api/twitch/save-config') {
    savesB.push(JSON.parse(opts.body));
    return { ok: true, status: 200, json: async () => ({ status: 'saved' }) };
  }
  if (url.startsWith('/api/obs/status')) return { ok: true, status: 200, json: async () => ({ ok: true, reason: 'ok', port: 4455 }) };
  if (url.startsWith('/api/youtube/live/status')) return { ok: true, status: 200, json: async () => ({}) };
  callNumB += 1;
  if (callNumB === 1) {
    return new Promise((_, reject) => { rejectStaleFail = reject; });
  }
  return { ok: true, status: 200, json: async () => JSON.parse(JSON.stringify(authedCfg)) };
});
vm.runInNewContext(code, sbB, { filename: jsPath });
await flush();
sbB.byId['api-token-input'].value = 'tok-ok';
sbB.byId['btn-save-token'].click();
await flush();
assert.strictEqual(sbB.byId['server-status-badge'].textContent, '接続中');
rejectStaleFail(new Error('late timeout'));
await flush();
assert.strictEqual(sbB.byId['server-status-badge'].textContent, '接続中', 'stale failure must not flip server to unavailable');
assert.strictEqual(sbB.byId['common-obs-audio-desktop'].value, 'FreshDesktop');
sbB.byId['common-kb-bgm-fade-out-ms'].value = '600';
sbB.byId['btn-common-obs-names-save'].click();
await flush();
assert.strictEqual(savesB.length, 1);

// Part C: Token apply resync failure sets serverUnavailable/configBlockedReason, blocks saves, and does not stick button
let failConfig = false;
const savesC = [];
const sbC = makeSandbox(async (url, opts) => {
  if (url === '/api/twitch/save-config') {
    savesC.push(JSON.parse(opts.body));
    return { ok: true, status: 200, json: async () => ({ status: 'saved' }) };
  }
  if (url.startsWith('/api/obs/status')) return { ok: true, status: 200, json: async () => ({ ok: true, reason: 'ok', port: 4455 }) };
  if (url.startsWith('/api/youtube/live/status')) return { ok: true, status: 200, json: async () => ({}) };
  if (failConfig) return { ok: false, status: 500, json: async () => ({ error: 'boom' }) };
  return { ok: true, status: 200, json: async () => JSON.parse(JSON.stringify(maskedCfg)) };
});
vm.runInNewContext(code, sbC, { filename: jsPath });
await flush();
failConfig = true;
sbC.byId['api-token-input'].value = 'tok-ok';
sbC.byId['btn-save-token'].click();
await flush();
assert.strictEqual(sbC.byId['server-status-badge'].textContent, '未接続');
assert.strictEqual(sbC.byId['toast-banner'].textContent, 'サーバー設定の読み込みに失敗しました');
assert.strictEqual(sbC.byId['btn-save-token'].disabled, false, 'failed resync must not leave apply button disabled');
sbC.byId['btn-ticker-save-presets'].click();
sbC.byId['common-obs-media-keyboard-bgm'].value = 'MustNotSave';
sbC.byId['btn-common-obs-names-save'].click();
await flush();
assert.strictEqual(savesC.length, 0, 'failed resync must block saves to protect existing config');

// Part D: Wrong token reopens token panel, then valid token recovers without reload
const sbD = makeSandbox(async (url) => {
  const authed = sbD.windowObj._appliedToken === 'good-token';
  if (url.startsWith('/api/obs/status')) {
    if (!authed) return { ok: false, status: 403, json: async () => ({ error: 'Forbidden' }) };
    return { ok: true, status: 200, json: async () => ({ ok: true, reason: 'ok', port: 4455 }) };
  }
  if (url.startsWith('/api/youtube/live/status')) return { ok: true, status: 200, json: async () => ({}) };
  return { ok: true, status: 200, json: async () => JSON.parse(JSON.stringify(authed ? authedCfg : maskedCfg)) };
});
vm.runInNewContext(code, sbD, { filename: jsPath });
await flush();
sbD.byId['api-token-input'].value = 'bad-token';
sbD.byId['btn-save-token'].click();
await flush();
assert.strictEqual(sbD.byId['token-panel'].hidden, false, 'wrong token must reopen token panel');
assert.strictEqual(sbD.byId['btn-save-token'].disabled, false);
assert.ok(sbD.byId['obs-status-badge'].textContent.includes('API トークンが必要'));

sbD.byId['api-token-input'].value = 'good-token';
sbD.byId['btn-save-token'].click();
await flush();
assert.strictEqual(sbD.byId['token-panel'].hidden, true);
assert.ok(sbD.byId['obs-status-badge'].textContent.includes('OBS 接続済み'));
assert.strictEqual(sbD.byId['common-obs-audio-desktop'].value, 'FreshDesktop');
""")

    def test_server_unavailable_recovery_via_refresh_and_token_apply(self):
        self._run_admin_script(r"""
const backCfg = defaultCfg({
  obs_audio_sources: { desktop: 'BackDesktop' },
  obs_media_sources: { keyboardBgm: 'BackKB' },
  keyboard_bgm_fade_out_ms: 900,
  keyboard_bgm_fade_in_ms: 1400,
});

// Part A: ST-1 recovery via #btn-obs-status-refresh clears serverUnavailable, configBlockedReason, badge, and stuck save button
let downA = true;
const savesA = [];
const sbA = makeSandbox(async (url, opts) => {
  if (url === '/api/twitch/save-config') {
    savesA.push(JSON.parse(opts.body));
    return { ok: true, status: 200, json: async () => ({ status: 'saved' }) };
  }
  if (downA) throw new Error('ECONNREFUSED');
  if (url.startsWith('/api/obs/status')) return { ok: true, status: 200, json: async () => ({ ok: true, reason: 'ok', port: 4455 }) };
  if (url.startsWith('/api/youtube/live/status')) return { ok: true, status: 200, json: async () => ({}) };
  return { ok: true, status: 200, json: async () => JSON.parse(JSON.stringify(backCfg)) };
}, { hash: '#integrations' });
vm.runInNewContext(code, sbA, { filename: jsPath });
await flush();
assert.strictEqual(sbA.byId['server-status-badge'].textContent, '未接続');
assert.ok(sbA.byId['obs-status-badge'].textContent.includes('サーバー未接続のため確認不可'));

// Clicking common obs names save while unavailable disables it in finally
sbA.byId['common-obs-media-keyboard-bgm'].value = 'ShouldBlock';
sbA.byId['btn-common-obs-names-save'].click();
await flush();
assert.strictEqual(savesA.length, 0);
assert.strictEqual(sbA.byId['btn-common-obs-names-save'].disabled, true);

// Switch to common tab, restore server, click refresh button (no reload)
const commonTabBtn = sbA.document.querySelectorAll('.tab-btn').find((b) => b.dataset.tab === 'common');
commonTabBtn.click();
downA = false;
sbA.byId['btn-obs-status-refresh'].click();
await flush();
assert.strictEqual(sbA.byId['server-status-badge'].textContent, '接続中');
assert.ok(sbA.byId['obs-status-badge'].textContent.includes('OBS 接続済み'));
assert.strictEqual(sbA.byId['btn-obs-status-refresh'].disabled, false);
assert.strictEqual(sbA.byId['btn-common-obs-names-save'].disabled, false, 'recovery must clear stuck disabled state');
assert.strictEqual(sbA.byId['common-obs-audio-desktop'].value, 'BackDesktop');
assert.strictEqual(sbA.byId['common-obs-media-keyboard-bgm'].value, 'BackKB');
assert.strictEqual(sbA.byId['tab-common'].hidden, false, 'refresh recovery must not force-switch back to URL hash tab');

sbA.byId['common-kb-bgm-fade-in-ms'].value = '2000';
sbA.byId['btn-common-obs-names-save'].click();
await flush();
assert.strictEqual(savesA.length, 1);
assert.deepStrictEqual(savesA[0], {
  obs_audio_sources: { desktop: 'BackDesktop' },
  obs_media_sources: { keyboardBgm: 'BackKB' },
  keyboard_bgm_fade_out_ms: 900,
  keyboard_bgm_fade_in_ms: 2000,
});

// Part B: ST-1 recovery via #btn-save-token clears serverUnavailable and stuck save button
let downB = true;
const savesB = [];
const sbB = makeSandbox(async (url, opts) => {
  if (url === '/api/twitch/save-config') {
    savesB.push(JSON.parse(opts.body));
    return { ok: true, status: 200, json: async () => ({ status: 'saved' }) };
  }
  if (downB) throw new Error('ECONNREFUSED');
  if (url.startsWith('/api/obs/status')) return { ok: true, status: 200, json: async () => ({ ok: true, reason: 'ok', port: 4455 }) };
  if (url.startsWith('/api/youtube/live/status')) return { ok: true, status: 200, json: async () => ({}) };
  return { ok: true, status: 200, json: async () => JSON.parse(JSON.stringify(backCfg)) };
});
vm.runInNewContext(code, sbB, { filename: jsPath });
await flush();
sbB.byId['common-obs-media-keyboard-bgm'].value = 'ShouldBlock';
sbB.byId['btn-common-obs-names-save'].click();
await flush();
assert.strictEqual(sbB.byId['btn-common-obs-names-save'].disabled, true);
assert.strictEqual(savesB.length, 0);

downB = false;
sbB.byId['api-token-input'].value = 'valid-token';
sbB.byId['btn-save-token'].click();
await flush();
assert.strictEqual(sbB.byId['server-status-badge'].textContent, '接続中');
assert.ok(sbB.byId['obs-status-badge'].textContent.includes('OBS 接続済み'));
assert.strictEqual(sbB.byId['btn-save-token'].disabled, false);
assert.strictEqual(sbB.byId['btn-common-obs-names-save'].disabled, false);
assert.strictEqual(sbB.byId['common-obs-audio-desktop'].value, 'BackDesktop');
sbB.byId['common-kb-bgm-fade-out-ms'].value = '700';
sbB.byId['btn-common-obs-names-save'].click();
await flush();
assert.strictEqual(savesB.length, 1);
assert.strictEqual(savesB[0].obs_audio_sources.desktop, 'BackDesktop');

// Part C: ST-2 / ST-3 corrupt config returned on token apply blocks saves and discards stale OBS status; repair recovers
let resolveSlowObs;
let cfgMode = 'ok';
const sbC = makeSandbox(async (url) => {
  if (url.startsWith('/api/obs/status')) {
    if (cfgMode === 'ok') {
      return new Promise((resolve) => { resolveSlowObs = resolve; });
    }
    return { ok: true, status: 200, json: async () => ({ ok: true, reason: 'ok', port: 4455 }) };
  }
  if (url.startsWith('/api/youtube/live/status')) return { ok: true, status: 200, json: async () => ({}) };
  if (cfgMode === 'corrupt') {
    return { ok: true, status: 200, json: async () => defaultCfg({ config_status: { status: 'corrupt', error: 'bad json detail' } }) };
  }
  return { ok: true, status: 200, json: async () => backCfg };
});
vm.runInNewContext(code, sbC, { filename: jsPath });
await flush();
cfgMode = 'corrupt';
sbC.byId['api-token-input'].value = 'tok';
sbC.byId['btn-save-token'].click();
await flush();
assert.strictEqual(sbC.byId['config-error-banner'].hidden, false);
assert.strictEqual(sbC.byId['config-error-detail'].textContent, 'bad json detail');
assert.ok(sbC.byId['obs-status-badge'].textContent.includes('設定破損'));
assert.strictEqual(sbC.byId['btn-common-obs-names-save'].disabled, true);

resolveSlowObs({ ok: true, status: 200, json: async () => ({ ok: true, reason: 'ok', port: 4455 }) });
await flush();
assert.ok(sbC.byId['obs-status-badge'].textContent.includes('設定破損'), 'stale OBS status must not overwrite corrupt state');

cfgMode = 'repaired';
sbC.byId['api-token-input'].value = 'tok';
sbC.byId['btn-save-token'].click();
await flush();
assert.strictEqual(sbC.byId['config-error-banner'].hidden, true);
assert.strictEqual(sbC.byId['btn-common-obs-names-save'].disabled, false);
assert.ok(sbC.byId['obs-status-badge'].textContent.includes('OBS 接続済み'));

// Part D: ST-2 corrupt -> repair -> #btn-obs-status-refresh recovers without reload or token apply
let cfgModeD = 'corrupt';
const obsUrlsD = [];
const sbD = makeSandbox(async (url) => {
  if (url.startsWith('/api/obs/status')) {
    obsUrlsD.push(url);
    return { ok: true, status: 200, json: async () => ({ ok: true, reason: 'ok', port: 4455 }) };
  }
  if (url.startsWith('/api/youtube/live/status')) return { ok: true, status: 200, json: async () => ({}) };
  if (cfgModeD === 'corrupt') {
    return { ok: true, status: 200, json: async () => defaultCfg({ config_status: { status: 'corrupt', error: 'corrupt on load' } }) };
  }
  return { ok: true, status: 200, json: async () => JSON.parse(JSON.stringify(backCfg)) };
}, { hash: '#integrations' });
vm.runInNewContext(code, sbD, { filename: jsPath });
await flush();
assert.strictEqual(sbD.byId['config-error-banner'].hidden, false);
assert.strictEqual(sbD.byId['config-error-detail'].textContent, 'corrupt on load');
assert.ok(sbD.byId['obs-status-badge'].textContent.includes('設定破損'));
assert.strictEqual(sbD.byId['btn-common-obs-names-save'].disabled, true);
assert.strictEqual(obsUrlsD.length, 0, 'corrupt initial load must not probe OBS status');

// Switch away from #integrations before repairing and clicking refresh
const commonTabBtnD = sbD.document.querySelectorAll('.tab-btn').find((b) => b.dataset.tab === 'common');
commonTabBtnD.click();
cfgModeD = 'repaired';
sbD.byId['btn-obs-status-refresh'].click();
await flush();
assert.strictEqual(sbD.byId['config-error-banner'].hidden, true, 'refresh after repair must hide corrupt banner');
assert.strictEqual(sbD.byId['btn-common-obs-names-save'].disabled, false, 'refresh after repair must re-enable save button');
assert.strictEqual(sbD.byId['btn-obs-status-refresh'].disabled, false);
assert.ok(sbD.byId['obs-status-badge'].textContent.includes('OBS 接続済み'));
assert.strictEqual(obsUrlsD[obsUrlsD.length - 1], '/api/obs/status?force=1');
assert.strictEqual(sbD.byId['common-obs-audio-desktop'].value, 'BackDesktop');
assert.strictEqual(sbD.byId['tab-common'].hidden, false, 'corrupt refresh recovery must not force-switch to URL hash tab');
""")


class TestKeyboardBgmFadeConfig(_AdminServerTestBase):
    def test_keyboard_bgm_fade_ms_validation_atomicity_and_corrupt_fallback(self):
        # 初期状態: 既存キー（Private 固有キー含む）を保存しておく
        server_config.save_twitch_config({
            "obs_media_sources": {"bgm": "PrivateBGM", "keyboardBgm": "InitKB"},
            "obs_filter_names": {"bgmFadeIn": "Fade In"},
            "obs_audio_sources": {"desktop": "Desktop Audio"},
        })

        # 既定値 1200 が GET /api/config で返ること
        st0, _, raw0 = _http_request(self.port, "GET", "/api/config")
        self.assertEqual(st0, 200)
        cfg0 = json.loads(raw0.decode("utf-8"))
        self.assertEqual(cfg0["keyboard_bgm_fade_out_ms"], 1200)
        self.assertEqual(cfg0["keyboard_bgm_fade_in_ms"], 1200)

        # 正常保存: 0〜10000 整数（0 即時切替・上限 10000 を含む）＋既存キー保全 (T2 / ST-4)
        st1, _, _ = _http_request(self.port, "POST", "/api/twitch/save-config", body={
            "obs_audio_sources": {"desktop": "MonitorAudio"},
            "obs_media_sources": {"keyboardBgm": "KB_BGM"},
            "keyboard_bgm_fade_out_ms": 0,
            "keyboard_bgm_fade_in_ms": 10000,
        })
        self.assertEqual(st1, 200)
        saved1 = server_config.load_twitch_config()
        self.assertEqual(saved1["keyboard_bgm_fade_out_ms"], 0)
        self.assertEqual(saved1["keyboard_bgm_fade_in_ms"], 10000)
        self.assertEqual(saved1["obs_media_sources"]["bgm"], "PrivateBGM")
        self.assertEqual(saved1["obs_media_sources"]["keyboardBgm"], "KB_BGM")
        self.assertEqual(saved1["obs_filter_names"]["bgmFadeIn"], "Fade In")

        # null は既定 1200 扱い
        st_null, _, _ = _http_request(self.port, "POST", "/api/twitch/save-config", body={
            "keyboard_bgm_fade_out_ms": None,
            "keyboard_bgm_fade_in_ms": 450,
        })
        self.assertEqual(st_null, 200)
        saved_null = server_config.load_twitch_config()
        self.assertEqual(saved_null["keyboard_bgm_fade_out_ms"], 1200)
        self.assertEqual(saved_null["keyboard_bgm_fade_in_ms"], 450)

        # 境界外・不正型は 400 拒否され、同一リクエストの他キーを含めてファイル無変更であること (T3 / T7 / ST-4)
        with open(self.config_path, "r", encoding="utf-8") as f:
            snapshot_before = f.read()

        invalid_values = ["", "1200", True, False, -1, 10001, 12.5, 1200.0, [], {}]
        for bad_val in invalid_values:
            st_bad, _, _ = _http_request(self.port, "POST", "/api/twitch/save-config", body={
                "obs_media_sources": {"keyboardBgm": "MUST_NOT_BE_SAVED"},
                "keyboard_bgm_fade_out_ms": bad_val,
            })
            self.assertEqual(st_bad, 400, f"fade_out_ms={bad_val!r} must be rejected with 400")
            st_bad_in, _, _ = _http_request(self.port, "POST", "/api/twitch/save-config", body={
                "obs_media_sources": {"keyboardBgm": "MUST_NOT_BE_SAVED"},
                "keyboard_bgm_fade_in_ms": bad_val,
            })
            self.assertEqual(st_bad_in, 400, f"fade_in_ms={bad_val!r} must be rejected with 400")

        with open(self.config_path, "r", encoding="utf-8") as f:
            snapshot_after = f.read()
        self.assertEqual(snapshot_after, snapshot_before, "rejected 400 requests must not modify twitch_config.json")

        # 読込時破損値は警告付きで 1200 フォールバックし、その後の正常保存で復帰すること (T4 / ST-2)
        corrupt_disk = json.loads(snapshot_before)
        corrupt_disk["keyboard_bgm_fade_out_ms"] = "corrupt"
        corrupt_disk["keyboard_bgm_fade_in_ms"] = True
        with open(self.config_path, "w", encoding="utf-8") as f:
            json.dump(corrupt_disk, f)
        server_config._CONFIG_CACHE["key"] = None
        server_config._CONFIG_CACHE["value"] = None

        st_corrupt_load, _, raw_corrupt = _http_request(self.port, "GET", "/api/config")
        self.assertEqual(st_corrupt_load, 200)
        cfg_corrupt = json.loads(raw_corrupt.decode("utf-8"))
        self.assertEqual(cfg_corrupt["keyboard_bgm_fade_out_ms"], 1200)
        self.assertEqual(cfg_corrupt["keyboard_bgm_fade_in_ms"], 1200)

        # 修復保存後に正常値へ復帰
        st_fix, _, _ = _http_request(self.port, "POST", "/api/twitch/save-config", body={
            "keyboard_bgm_fade_out_ms": 600,
            "keyboard_bgm_fade_in_ms": 1800,
        })
        self.assertEqual(st_fix, 200)
        st_after_fix, _, raw_after_fix = _http_request(self.port, "GET", "/api/config")
        self.assertEqual(st_after_fix, 200)
        cfg_fixed = json.loads(raw_after_fix.decode("utf-8"))
        self.assertEqual(cfg_fixed["keyboard_bgm_fade_out_ms"], 600)
        self.assertEqual(cfg_fixed["keyboard_bgm_fade_in_ms"], 1800)

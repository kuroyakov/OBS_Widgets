"""
開発者コンソール登録の画面内ガイド強化・外部連携 API のテスト (Issue #155)
- Twitch / TwitCasting / YouTube 枠作成 API の認証情報保存・疎通確認（モック HTTP）
- Secret 非露出（GET /api/config・保存応答・疎通応答）と空欄上書き防止 (T2)
- TwitCasting / YouTube 保存後のサーバー再起動なし認可遷移
- YouTube JSON 検証（installed/web 構造・redirect_uris・0o600 原子保存・不正入力 400 副作用なし）
- エラー分類 (T6): 未設定 / 未認可 / 認可エラー / ネットワークエラー / Redirect URI 不一致 / スコープ不足
- セキュリティ: LAN 未認証・Origin: null・越境 Origin（多値ヘッダ含む）・不正 JSON を 400/403 で拒否し副作用なし (T7)
- Redirect URI 生成（Twitch/TwitCasting は現在ポート反映、YouTube は 8080 固定）
- Admin UI / CommentViewer/settings.html 静的検証と JS 構文検証 (node --check, timeout=10)
"""

import http.client
import json
import os
import shutil
import stat
import subprocess
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

from server import config as server_config
from server import handler as server_handler
from server import twitcasting_chat as tc_chat
from server import twitch_api
from server import youtube_live_api as yt_api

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


class _ConsoleGuideServerBase(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_config_file = server_config.CONFIG_FILE
        self._orig_env_local = server_config.ENV_LOCAL_JS_FILE
        self._orig_cache = dict(server_config._CONFIG_CACHE)
        self._orig_yt_secret = yt_api.YOUTUBE_CLIENT_SECRET_FILE
        self._orig_yt_state = yt_api.YOUTUBE_API_STATE_FILE

        self.config_path = os.path.join(self._tmpdir.name, "twitch_config.json")
        self.yt_secret_path = os.path.join(self._tmpdir.name, "youtube_api_client_secret.json")
        self.yt_state_path = os.path.join(self._tmpdir.name, "youtube_api_state.json")

        server_config.CONFIG_FILE = self.config_path
        server_config.ENV_LOCAL_JS_FILE = os.path.join(self._tmpdir.name, "missing-env.local.js")
        server_config._CONFIG_CACHE["key"] = None
        server_config._CONFIG_CACHE["value"] = None
        server_config._CONFIG_CACHE["status"] = None

        yt_api.YOUTUBE_CLIENT_SECRET_FILE = self.yt_secret_path
        yt_api.YOUTUBE_API_STATE_FILE = self.yt_state_path
        yt_api._clear_token_cache()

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
        yt_api.YOUTUBE_CLIENT_SECRET_FILE = self._orig_yt_secret
        yt_api.YOUTUBE_API_STATE_FILE = self._orig_yt_state
        yt_api._clear_token_cache()
        self._tmpdir.cleanup()


class TestRedirectUriGeneration(_ConsoleGuideServerBase):
    def test_api_config_reflects_dynamic_port_and_fixed_youtube_8080(self):
        st, _, raw = _http_request(
            self.port,
            "GET",
            "/api/config",
            headers={"Host": f"localhost:{self.port}"},
        )
        self.assertEqual(st, 200)
        cfg = json.loads(raw.decode("utf-8"))
        uris = cfg["redirect_uris"]
        self.assertEqual(uris["twitch"], f"http://localhost:{self.port}/api/twitch/callback")
        self.assertEqual(uris["twitcasting"], f"http://localhost:{self.port}/api/twitcasting/callback")
        self.assertEqual(uris["youtube"], "http://localhost:8080/api/youtube/callback")
        self.assertEqual(cfg["server_port"], self.port)


class TestTwitchAndTwitCastingSaveAndTest(_ConsoleGuideServerBase):
    def test_twitch_save_secret_non_exposure_and_blank_preservation(self):
        secret_val = "TWITCH_SUPER_SECRET_XYZ_987"
        with mock.patch.object(
            server_handler,
            "validate_twitch_token",
            return_value={"valid": False, "scopes": [], "missing_scopes": list(server_config.REQUIRED_SCOPES)},
        ):
            st, _, raw_save = _http_request(
                self.port,
                "POST",
                "/api/twitch/save-config",
                body={"client_id": "tw-cid-1", "client_secret": secret_val},
            )
            self.assertEqual(st, 200)
            self.assertNotIn(secret_val, raw_save.decode("utf-8"))

            # GET /api/config must NOT expose client_secret
            st_cfg, _, raw_cfg = _http_request(self.port, "GET", "/api/config")
            self.assertEqual(st_cfg, 200)
            self.assertNotIn(secret_val, raw_cfg.decode("utf-8"))
            cfg = json.loads(raw_cfg.decode("utf-8"))
            self.assertTrue(cfg["twitch_has_client_secret"])
            self.assertEqual(cfg["client_id"], "tw-cid-1")

            # Empty/whitespace secret submit must preserve existing secret (T2)
            st2, _, _ = _http_request(
                self.port,
                "POST",
                "/api/twitch/save-config",
                body={"client_id": "tw-cid-2", "client_secret": "   "},
            )
            self.assertEqual(st2, 200)
            saved = server_config.load_twitch_config()
            self.assertEqual(saved["client_id"], "tw-cid-2")
            self.assertEqual(saved["client_secret"], secret_val)

    def test_twitch_connection_test_error_classifications(self):
        # 1. unconfigured
        st, _, raw = _http_request(self.port, "POST", "/api/twitch/connection-test", body={})
        self.assertEqual(st, 200)
        res = json.loads(raw.decode("utf-8"))
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_category"], "unconfigured")
        self.assertFalse(res["transient"])

        # 2. unauthorized (client_id set, no access_token)
        server_config.save_twitch_config({"client_id": "cid-ok", "client_secret": "sec-hidden"})
        st, _, raw = _http_request(self.port, "POST", "/api/twitch/connection-test", body={})
        res = json.loads(raw.decode("utf-8"))
        self.assertEqual(res["error_category"], "unauthorized")
        self.assertTrue(res["stages"]["credentials_configured"])
        self.assertFalse(res["stages"]["oauth_authorized"])
        self.assertNotIn("sec-hidden", raw.decode("utf-8"))

        # 3. ok
        server_config.save_twitch_config({"access_token": "tok-hidden"})
        with mock.patch.object(
            twitch_api,
            "validate_twitch_token",
            return_value={
                "valid": True,
                "login": "streamer1",
                "user_id": "42",
                "scopes": list(server_config.REQUIRED_SCOPES),
                "missing_scopes": [],
            },
        ):
            st, _, raw = _http_request(self.port, "POST", "/api/twitch/connection-test", body={})
            res = json.loads(raw.decode("utf-8"))
            self.assertTrue(res["ok"])
            self.assertTrue(res["stages"]["api_ok"])
            self.assertEqual(res["login"], "streamer1")
            self.assertNotIn("tok-hidden", raw.decode("utf-8"))
            self.assertNotIn("sec-hidden", raw.decode("utf-8"))

        # 4. insufficient_scope
        with mock.patch.object(
            twitch_api,
            "validate_twitch_token",
            return_value={
                "valid": True,
                "login": "streamer1",
                "scopes": [],
                "missing_scopes": ["channel:manage:broadcast"],
            },
        ):
            st, _, raw = _http_request(self.port, "POST", "/api/twitch/connection-test", body={})
            res = json.loads(raw.decode("utf-8"))
            self.assertFalse(res["ok"])
            self.assertEqual(res["error_category"], "insufficient_scope")
            self.assertFalse(res["transient"])

        # 5. auth_error
        with mock.patch.object(
            twitch_api,
            "validate_twitch_token",
            return_value={"valid": False, "error_type": "auth_error", "status_code": 401, "scopes": [], "missing_scopes": []},
        ):
            st, _, raw = _http_request(self.port, "POST", "/api/twitch/connection-test", body={})
            res = json.loads(raw.decode("utf-8"))
            self.assertEqual(res["error_category"], "auth_error")
            self.assertFalse(res["transient"])

        # 6. network_error (transient)
        with mock.patch.object(
            twitch_api,
            "validate_twitch_token",
            return_value={"valid": False, "error": "timed out", "error_type": "network_error", "scopes": [], "missing_scopes": []},
        ):
            st, _, raw = _http_request(self.port, "POST", "/api/twitch/connection-test", body={})
            res = json.loads(raw.decode("utf-8"))
            self.assertEqual(res["error_category"], "network_error")
            self.assertTrue(res["transient"])

    def test_twitcasting_save_no_restart_oauth_and_connection_test(self):
        tc_secret = "TC_SUPER_SECRET_VALUE_456"
        with mock.patch.object(
            server_handler,
            "validate_twitch_token",
            return_value={"valid": False, "scopes": [], "missing_scopes": []},
        ):
            st, _, raw_save = _http_request(
                self.port,
                "POST",
                "/api/twitch/save-config",
                body={
                    "twitcasting_client_id": "tc-cid-1",
                    "twitcasting_client_secret": tc_secret,
                },
            )
            self.assertEqual(st, 200)
            self.assertNotIn(tc_secret, raw_save.decode("utf-8"))

            # GET /api/config must not expose twitcasting_client_secret
            st_cfg, _, raw_cfg = _http_request(self.port, "GET", "/api/config")
            self.assertEqual(st_cfg, 200)
            self.assertNotIn(tc_secret, raw_cfg.decode("utf-8"))
            cfg = json.loads(raw_cfg.decode("utf-8"))
            self.assertTrue(cfg["twitcasting_has_client_secret"])
            self.assertTrue(cfg["twitcasting_has_client_credentials"])
            self.assertEqual(cfg["twitcasting_client_id"], "tc-cid-1")

            # Empty secret submit preserves existing secret (T2)
            st_empty, _, _ = _http_request(
                self.port,
                "POST",
                "/api/twitch/save-config",
                body={"twitcasting_client_id": "tc-cid-2", "twitcasting_client_secret": ""},
            )
            self.assertEqual(st_empty, 200)
            saved = server_config.load_twitch_config()
            self.assertEqual(saved["twitcasting_client_id"], "tc-cid-2")
            self.assertEqual(saved["twitcasting_client_secret"], tc_secret)

        # Without server restart, /api/twitcasting/auth immediately redirects (302)
        st_auth, hdrs_auth, _ = _http_request(self.port, "GET", "/api/twitcasting/auth")
        self.assertEqual(st_auth, 302)
        self.assertIn("client_id=tc-cid-2", hdrs_auth.get("Location", ""))

        # Connection test: unauthorized -> ok -> auth_error -> network_error
        st_unauth, _, raw_unauth = _http_request(self.port, "POST", "/api/twitcasting/connection-test", body={})
        self.assertEqual(st_unauth, 200)
        res_unauth = json.loads(raw_unauth.decode("utf-8"))
        self.assertEqual(res_unauth["error_category"], "unauthorized")
        self.assertNotIn(tc_secret, raw_unauth.decode("utf-8"))

        server_config.save_twitch_config({"twitcasting_access_token": "tc-tok-hidden"})
        with mock.patch.object(
            tc_chat,
            "verify_twitcasting_credentials",
            return_value={"user": {"screen_id": "my_tc", "name": "My TC"}},
        ):
            st_ok, _, raw_ok = _http_request(self.port, "POST", "/api/twitcasting/connection-test", body={})
            self.assertEqual(st_ok, 200)
            res_ok = json.loads(raw_ok.decode("utf-8"))
            self.assertTrue(res_ok["ok"])
            self.assertTrue(res_ok["stages"]["api_ok"])
            self.assertEqual(res_ok["user"]["screen_id"], "my_tc")
            self.assertNotIn("tc-tok-hidden", raw_ok.decode("utf-8"))
            self.assertNotIn(tc_secret, raw_ok.decode("utf-8"))

        with mock.patch.object(
            tc_chat,
            "verify_twitcasting_credentials",
            side_effect=tc_chat.TwitCastingApiError("invalid token", status_code=401),
        ):
            st_err, _, raw_err = _http_request(self.port, "POST", "/api/twitcasting/connection-test", body={})
            res_err = json.loads(raw_err.decode("utf-8"))
            self.assertEqual(res_err["error_category"], "auth_error")
            self.assertFalse(res_err["transient"])

        with mock.patch.object(
            tc_chat,
            "verify_twitcasting_credentials",
            side_effect=tc_chat.TwitCastingApiError("timeout", status_code=502),
        ):
            st_net, _, raw_net = _http_request(self.port, "POST", "/api/twitcasting/connection-test", body={})
            res_net = json.loads(raw_net.decode("utf-8"))
            self.assertEqual(res_net["error_category"], "network_error")
            self.assertTrue(res_net["transient"])


class TestYouTubeClientSecretAndConnectionTest(_ConsoleGuideServerBase):
    def test_youtube_json_save_0600_no_restart_auth_and_manual_blank_secret_preservation(self):
        yt_secret_val = "YT_CLIENT_SECRET_TOP_SECRET_111"
        raw_google_json = json.dumps({
            "web": {
                "client_id": "yt-cid-1.apps.googleusercontent.com",
                "client_secret": yt_secret_val,
                "redirect_uris": ["http://localhost:8080/api/youtube/callback"],
            }
        })
        st, _, raw = _http_request(
            self.port,
            "POST",
            "/api/youtube/live/client-secret",
            body={"raw_json": raw_google_json},
        )
        self.assertEqual(st, 200)
        self.assertNotIn(yt_secret_val, raw.decode("utf-8"))
        data = json.loads(raw.decode("utf-8"))
        self.assertTrue(data["live_status"]["client_secret_configured"])
        self.assertFalse(data["live_status"]["redirect_uri_warning"])
        self.assertTrue(os.path.isfile(self.yt_secret_path))
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(os.stat(self.yt_secret_path).st_mode), 0o600)

        # Without server restart, /api/youtube/auth immediately redirects (302)
        st_auth, hdrs_auth, _ = _http_request(self.port, "GET", "/api/youtube/auth")
        self.assertEqual(st_auth, 302)
        self.assertIn("yt-cid-1.apps.googleusercontent.com", hdrs_auth.get("Location", ""))

        # Manual update with blank client_secret preserves existing secret (T2)
        st_man, _, raw_man = _http_request(
            self.port,
            "POST",
            "/api/youtube/live/client-secret",
            body={"client_id": "yt-cid-2.apps.googleusercontent.com", "client_secret": "   ", "client_type": "installed"},
        )
        self.assertEqual(st_man, 200)
        self.assertNotIn(yt_secret_val, raw_man.decode("utf-8"))
        creds = yt_api.load_client_secret(self.yt_secret_path)
        self.assertEqual(creds["client_id"], "yt-cid-2.apps.googleusercontent.com")
        self.assertEqual(creds["client_secret"], yt_secret_val)
        self.assertEqual(creds["client_type"], "installed")

    def test_youtube_invalid_json_rejected_400_without_side_effects(self):
        invalid_payloads = [
            {},
            {"raw_json": "{broken-json"},
            {"raw_json": "[]"},
            {"raw_json": json.dumps({"other": {"client_id": "a", "client_secret": "b"}})},
            {"raw_json": json.dumps({"web": {"client_id": "YOUR_CLIENT_ID", "client_secret": "real"}})},
            {"raw_json": json.dumps({"web": {"client_id": "cid", "client_secret": "sec", "redirect_uris": "not-list"}})},
            {"raw_json": json.dumps({"installed": {"client_id": "cid\nnewline", "client_secret": "sec"}})},
            {"client_id": "cid-only", "client_secret": ""},
            {"client_id": "cid", "client_secret": "sec", "client_type": "invalid"},
        ]
        for payload in invalid_payloads:
            st, _, raw = _http_request(self.port, "POST", "/api/youtube/live/client-secret", body=payload)
            self.assertEqual(st, 400, f"Expected 400 for {payload!r}, got {st}: {raw}")
            self.assertFalse(os.path.exists(self.yt_secret_path), f"Must not create file for {payload!r}")

    def test_youtube_connection_test_classifications(self):
        # 1. unconfigured
        st, _, raw = _http_request(self.port, "POST", "/api/youtube/live/connection-test", body={})
        self.assertEqual(st, 200)
        res = json.loads(raw.decode("utf-8"))
        self.assertEqual(res["error_category"], "unconfigured")

        # 2. redirect_uri_mismatch (web JSON without 8080 callback)
        yt_api.save_client_secret(
            raw_json={
                "web": {
                    "client_id": "yt-cid",
                    "client_secret": "yt-sec-hidden",
                    "redirect_uris": ["http://localhost:9999/api/youtube/callback"],
                }
            }
        )
        st, _, raw = _http_request(self.port, "POST", "/api/youtube/live/connection-test", body={})
        res = json.loads(raw.decode("utf-8"))
        self.assertEqual(res["error_category"], "redirect_uri_mismatch")
        self.assertTrue(res["redirect_uri_warning"])
        self.assertNotIn("yt-sec-hidden", raw.decode("utf-8"))

        # 3. unauthorized (valid redirect_uri, no refresh_token)
        yt_api.save_client_secret(
            raw_json={
                "web": {
                    "client_id": "yt-cid",
                    "client_secret": "yt-sec-hidden",
                    "redirect_uris": ["http://localhost:8080/api/youtube/callback"],
                }
            }
        )
        st, _, raw = _http_request(self.port, "POST", "/api/youtube/live/connection-test", body={})
        res = json.loads(raw.decode("utf-8"))
        self.assertEqual(res["error_category"], "unauthorized")

        # 4. ok (mocked _youtube_api_request)
        yt_api._write_state_atomic(
            {
                **yt_api._default_state(),
                "refresh_token": "yt-ref-hidden",
                "channel_id": "UC_TEST",
                "channel_title": "My Channel",
            },
            self.yt_state_path,
        )
        with mock.patch.object(
            yt_api,
            "_youtube_api_request",
            return_value={"items": [{"snippet": {"title": "My Channel"}}]},
        ):
            st, _, raw = _http_request(self.port, "POST", "/api/youtube/live/connection-test", body={})
            res = json.loads(raw.decode("utf-8"))
            self.assertTrue(res["ok"])
            self.assertTrue(res["stages"]["api_ok"])
            self.assertEqual(res["channel_title"], "My Channel")
            self.assertNotIn("yt-ref-hidden", raw.decode("utf-8"))
            self.assertNotIn("yt-sec-hidden", raw.decode("utf-8"))

        # 5. network_error (transient, does NOT mark reauth_required)
        with mock.patch.object(
            yt_api,
            "_youtube_api_request",
            side_effect=yt_api.YouTubeLiveApiError("net fail", category="other", status_code=502, reason="network_error"),
        ):
            st, _, raw = _http_request(self.port, "POST", "/api/youtube/live/connection-test", body={})
            res = json.loads(raw.decode("utf-8"))
            self.assertEqual(res["error_category"], "network_error")
            self.assertTrue(res["transient"])
            self.assertFalse(yt_api.load_youtube_api_state(self.yt_state_path)["reauth_required"])

        # 6. insufficient_scope
        with mock.patch.object(
            yt_api,
            "_youtube_api_request",
            side_effect=yt_api.YouTubeLiveApiError("scope", category="auth_expired", status_code=401, reason="insufficientPermissions"),
        ):
            st, _, raw = _http_request(self.port, "POST", "/api/youtube/live/connection-test", body={})
            res = json.loads(raw.decode("utf-8"))
            self.assertEqual(res["error_category"], "insufficient_scope")
            self.assertFalse(res["transient"])


class TestSecurityGuards(_ConsoleGuideServerBase):
    def test_lan_unauth_cross_origin_null_origin_and_bad_json_rejected_without_side_effects(self):
        endpoints = (
            "/api/twitch/connection-test",
            "/api/twitcasting/connection-test",
            "/api/youtube/live/client-secret",
            "/api/youtube/live/connection-test",
        )
        for ep in endpoints:
            # LAN unauthenticated -> 403
            with mock.patch.object(server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False):
                st, _, _ = _http_request(self.port, "POST", ep, body={"client_id": "x", "client_secret": "y"})
                self.assertEqual(st, 403, f"LAN unauth must be 403 on {ep}")

            # Origin: null -> 403
            st_null, _, _ = _http_request(
                self.port, "POST", ep, body={"client_id": "x", "client_secret": "y"}, headers={"Origin": "null"}
            )
            self.assertEqual(st_null, 403, f"Origin: null must be 403 on {ep}")

            # Cross-origin without token -> 403
            st_xorig, _, _ = _http_request(
                self.port,
                "POST",
                ep,
                body={"client_id": "x", "client_secret": "y"},
                headers={"Origin": "https://evil.example"},
            )
            self.assertEqual(st_xorig, 403, f"Cross-origin must be 403 on {ep}")

            # Invalid JSON body -> 400
            st_bad, _, _ = _http_request(self.port, "POST", ep, body=b"{not-json")
            self.assertEqual(st_bad, 400, f"Invalid JSON must be 400 on {ep}")

        self.assertFalse(os.path.exists(self.yt_secret_path))

    def test_lan_with_valid_token_allowed_for_youtube_save_and_tests(self):
        token = server_config.get_or_create_api_token()
        with mock.patch.object(server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False):
            st, _, _ = _http_request(
                self.port,
                "POST",
                "/api/youtube/live/client-secret",
                body={"client_id": "lan-cid", "client_secret": "lan-sec"},
                headers={"X-Widget-Token": token},
            )
            self.assertEqual(st, 200)
            self.assertTrue(os.path.isfile(self.yt_secret_path))

            st_tc, _, _ = _http_request(
                self.port,
                "POST",
                "/api/twitcasting/connection-test",
                body={},
                headers={"X-Widget-Token": token},
            )
            self.assertEqual(st_tc, 200)


class TestUiStaticAndJsSyntax(unittest.TestCase):
    def test_admin_html_has_integrations_guide_links_and_8080_notice(self):
        admin_html = os.path.join(REPO_ROOT, "Admin", "index.html")
        with open(admin_html, "r", encoding="utf-8") as f:
            text = f.read()
        self.assertIn('data-tab="integrations"', text)
        self.assertIn("https://dev.twitch.tv/console/apps", text)
        self.assertIn("https://twitcasting.tv/developer.php", text)
        self.assertIn("https://console.cloud.google.com/apis/credentials", text)
        self.assertIn("ポート 8080 固定", text)
        self.assertIn('id="ext-yt-dropzone"', text)
        self.assertIn('id="ext-yt-client-id"', text)
        self.assertIn('id="btn-ext-twitch-test"', text)
        self.assertIn('id="btn-ext-tc-test"', text)
        self.assertIn('id="btn-ext-yt-test"', text)

    def test_comment_viewer_settings_links_to_admin_integrations(self):
        cv_html = os.path.join(REPO_ROOT, "CommentViewer", "settings.html")
        with open(cv_html, "r", encoding="utf-8") as f:
            text = f.read()
        self.assertIn('href="/admin/#integrations"', text)
        self.assertNotIn("tc-setup-guide", text)
        self.assertNotIn("yt-live-setup-guide", text)

    def test_js_syntax_check(self):
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node is not available")
        for rel in ("Admin/js/admin.js", "CommentViewer/js/settings.js"):
            js_path = os.path.join(REPO_ROOT, rel)
            proc = subprocess.run(
                [node_bin, "--check", js_path],
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(proc.returncode, 0, f"node --check failed for {rel}: {proc.stderr}")


if __name__ == "__main__":
    unittest.main()

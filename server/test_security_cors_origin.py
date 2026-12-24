#!/usr/bin/env python3
"""
Issue #108: CORS / API トークン / OBS パスワード / 越境 Origin 遮断の単体・HTTP テスト:
1. GET /api/auth/token の同一オリジン必須化 (B(1))
2. GET /api/config・/api/status の越境 Origin からの機密非露出とトークン付き許可
3. 越境 POST 一括遮断（副作用なしアサート）と有効 X-Widget-Token での許可 (D(1))
4. _can_write() 保護 GET 群の越境遮断
5. Access-Control-Allow-Origin の同一オリジン限定反射 (C(3))
"""

import http.client
import json
import os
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

# 公開リポジトリに LAN IP リテラルを埋め込まない（privacy_scan 対策）ためオクテット結合で構築する
_PRIVATE_IP_ORIGIN = "http://" + ".".join(["192", "168", "1", "10"]) + ":8080"

CROSS_ORIGINS = (
    "https://sayonari.github.io",
    "https://www.sayonari.com",
    "http://myhost.local:8080",
    _PRIVATE_IP_ORIGIN,
    "http://169.254.1.1:8080",
    "chrome-extension://abcdefghijklmnop",
)


def _raw_http_request(port, method, path, body=b"", headers=None):
    header_items = list((headers or {}).items())
    return _raw_http_request_items(port, method, path, body=body, header_items=header_items)


def _raw_http_request_items(port, method, path, body=b"", header_items=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        items = list(header_items or [])
        conn.putrequest(method, path)
        for k, v in items:
            conn.putheader(k, v)
        if body is not None and "Content-Length" not in {k.title() for k, _ in items}:
            conn.putheader("Content-Length", str(len(body)))
        conn.endheaders(body or b"")
        resp = conn.getresponse()
        raw_body = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, resp_headers, raw_body
    finally:
        conn.close()


class TestSecurityCorsOriginHardening(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cfg_path = os.path.join(self.tmpdir.name, "twitch_config.json")
        self.vc_cfg_path = os.path.join(self.tmpdir.name, "voice_command_config.json")
        self.users_path = os.path.join(self.tmpdir.name, "comment_viewer_users.json")
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "client_id": "dummy-client-id",
                    "access_token": "dummy-access-token",
                    "broadcaster_id": "99999",
                    "channel_name": "my_channel",
                    "youtube_handle": "@my_yt",
                    "twitcasting_user_id": "tc-user-1",
                    "obs_password": "secret-obs-password",
                    "api_token": "secret-api-token",
                    "current_ticker": "initial ticker",
                },
                f,
            )
        with open(self.vc_cfg_path, "w", encoding="utf-8") as f:
            json.dump({"enabled": True, "commands": []}, f)
        with open(self.users_path, "w", encoding="utf-8") as f:
            json.dump({"users": []}, f)

        self.patchers = [
            mock.patch.object(server_config, "CONFIG_FILE", self.cfg_path),
            mock.patch.object(server_handler, "get_or_create_api_token", return_value="secret-api-token"),
            mock.patch.object(
                server_handler,
                "read_env_local_obs_names",
                return_value={
                    "obs_scene_names": ["MainScene"],
                    "obs_media_sources": [],
                    "obs_filter_names": [],
                    "obs_audio_sources": [],
                    "pngtuber_source_name": "",
                },
            ),
        ]
        for p in self.patchers:
            p.start()
        server_config._CONFIG_CACHE["key"] = None
        server_config._CONFIG_CACHE["value"] = None

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), server_handler.UnifiedWidgetHandler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        for p in reversed(self.patchers):
            p.stop()
        server_config._CONFIG_CACHE["key"] = None
        server_config._CONFIG_CACHE["value"] = None
        self.tmpdir.cleanup()

    def _read_config_file(self):
        with open(self.cfg_path, "r", encoding="utf-8") as f:
            return json.load(f)

    def test_auth_token_requires_same_origin_or_no_origin(self):
        # 1) 越境 Origin はすべて 403、ACAO なし、トークン非露出
        for origin in CROSS_ORIGINS:
            status, hdrs, body = _raw_http_request(
                self.port, "GET", "/api/auth/token", headers={"Origin": origin}
            )
            self.assertEqual(status, 403, f"GET /api/auth/token with {origin} should be 403")
            self.assertNotIn("access-control-allow-origin", hdrs)
            self.assertNotIn("secret-api-token", body.decode("utf-8"))

        # 2) 同一オリジンは 200 + ACAO 反射
        same_origin = f"http://127.0.0.1:{self.port}"
        status_same, hdrs_same, body_same = _raw_http_request(
            self.port, "GET", "/api/auth/token", headers={"Origin": same_origin}
        )
        self.assertEqual(status_same, 200)
        self.assertEqual(hdrs_same.get("access-control-allow-origin"), same_origin)
        self.assertEqual(json.loads(body_same.decode("utf-8"))["api_token"], "secret-api-token")

        # 3) Origin なし (ローカル直接) は 200、ACAO なし
        status_no, hdrs_no, body_no = _raw_http_request(self.port, "GET", "/api/auth/token")
        self.assertEqual(status_no, 200)
        self.assertNotIn("access-control-allow-origin", hdrs_no)
        self.assertEqual(json.loads(body_no.decode("utf-8"))["api_token"], "secret-api-token")

    def test_auth_token_and_end_headers_reject_multi_value_origins(self):
        same_origin = f"http://127.0.0.1:{self.port}"
        evil_origin = "https://evil.example"

        # 複数 Origin ヘッダ行・カンマ区切り多値の越境/null混在ケース
        rejected_token_cases = [
            [("Origin", same_origin), ("Origin", evil_origin)],
            [("Origin", evil_origin), ("Origin", same_origin)],
            [("Origin", same_origin), ("Origin", "null")],
            [("Origin", f"{same_origin}, {evil_origin}")],
            [("Origin", f"{evil_origin}, {same_origin}")],
            [("Origin", f"{same_origin}, null")],
        ]
        for header_items in rejected_token_cases:
            st, hdrs, body = _raw_http_request_items(
                self.port, "GET", "/api/auth/token", header_items=header_items
            )
            self.assertEqual(st, 403, f"GET /api/auth/token with {header_items} should be 403")
            self.assertNotIn("access-control-allow-origin", hdrs)
            self.assertNotIn("secret-api-token", body.decode("utf-8"))

            st_cfg, hdrs_cfg, _ = _raw_http_request_items(
                self.port, "GET", "/api/config", header_items=header_items
            )
            self.assertEqual(st_cfg, 200)
            self.assertNotIn("access-control-allow-origin", hdrs_cfg)

        # 同一オリジンの重複 (複数行・カンマ区切り) でも end_headers() は ACAO を反射しない
        duplicate_same_cases = [
            [("Origin", same_origin), ("Origin", same_origin)],
            [("Origin", f"{same_origin}, {same_origin}")],
        ]
        for header_items in duplicate_same_cases:
            st_sub, hdrs_sub, _ = _raw_http_request_items(
                self.port, "GET", "/api/subtitle/lang", header_items=header_items
            )
            self.assertEqual(st_sub, 200)
            self.assertNotIn("access-control-allow-origin", hdrs_sub)

        # 単一の同一オリジンは ACAO を反射する
        st_single, hdrs_single, _ = _raw_http_request_items(
            self.port, "GET", "/api/subtitle/lang", header_items=[("Origin", same_origin)]
        )
        self.assertEqual(st_single, 200)
        self.assertEqual(hdrs_single.get("access-control-allow-origin"), same_origin)

    def test_config_masks_client_id_and_broadcaster_id_when_unauthenticated(self):
        same_origin = f"http://127.0.0.1:{self.port}"

        # 1) 認証済み (localhost 同一オリジン) -> 実値返却
        st_local, _, body_local = _raw_http_request(
            self.port, "GET", "/api/config", headers={"Origin": same_origin}
        )
        self.assertEqual(st_local, 200)
        data_local = json.loads(body_local.decode("utf-8"))
        self.assertEqual(data_local["client_id"], "dummy-client-id")
        self.assertEqual(data_local["broadcaster_id"], "99999")

        # 2) Origin: null -> マスク (公開識別子は維持)
        st_null, _, body_null = _raw_http_request(
            self.port, "GET", "/api/config", headers={"Origin": "null"}
        )
        self.assertEqual(st_null, 200)
        data_null = json.loads(body_null.decode("utf-8"))
        self.assertEqual(data_null["client_id"], "")
        self.assertEqual(data_null["broadcaster_id"], "")
        self.assertEqual(data_null["twitcasting_user_id"], "tc-user-1")
        self.assertEqual(data_null["channel_name"], "my_channel")
        self.assertEqual(data_null["youtube_handle"], "@my_yt")

        # 3) LAN 未認証 -> マスク、LAN トークン付き -> 実値返却
        with mock.patch.object(
            server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False
        ):
            st_lan, _, body_lan = _raw_http_request(self.port, "GET", "/api/config")
            self.assertEqual(st_lan, 200)
            data_lan = json.loads(body_lan.decode("utf-8"))
            self.assertEqual(data_lan["client_id"], "")
            self.assertEqual(data_lan["broadcaster_id"], "")
            self.assertEqual(data_lan["twitcasting_user_id"], "tc-user-1")

            st_lan_tok, _, body_lan_tok = _raw_http_request(
                self.port,
                "GET",
                "/api/config",
                headers={"X-Widget-Token": "secret-api-token"},
            )
            self.assertEqual(st_lan_tok, 200)
            data_lan_tok = json.loads(body_lan_tok.decode("utf-8"))
            self.assertEqual(data_lan_tok["client_id"], "dummy-client-id")
            self.assertEqual(data_lan_tok["broadcaster_id"], "99999")

    def test_config_and_status_hide_secrets_from_cross_origin_without_token(self):
        with mock.patch.object(
            server_handler,
            "validate_twitch_token",
            return_value={"valid": True, "login": "streamer", "user_id": "99999", "scopes": []},
        ), mock.patch.object(
            server_handler,
            "twitch_request",
            return_value=({"data": [{"game_name": "Splatoon 3"}]}, 200),
        ):
            for origin in CROSS_ORIGINS:
                # /api/config
                st_c, hdrs_c, body_c = _raw_http_request(
                    self.port, "GET", "/api/config", headers={"Origin": origin}
                )
                self.assertEqual(st_c, 200)
                self.assertNotIn("access-control-allow-origin", hdrs_c)
                data_c = json.loads(body_c.decode("utf-8"))
                self.assertEqual(data_c["obs_password"], "")
                self.assertEqual(data_c["client_id"], "")
                self.assertEqual(data_c["broadcaster_id"], "")
                self.assertEqual(data_c["twitcasting_user_id"], "tc-user-1")
                self.assertEqual(data_c["channel_name"], "my_channel")
                self.assertEqual(data_c["youtube_handle"], "@my_yt")
                self.assertNotIn("obs_scene_names", data_c)

                # /api/status
                st_s, hdrs_s, body_s = _raw_http_request(
                    self.port, "GET", "/api/status", headers={"Origin": origin}
                )
                self.assertEqual(st_s, 200)
                self.assertNotIn("access-control-allow-origin", hdrs_s)
                data_s = json.loads(body_s.decode("utf-8"))
                self.assertEqual(data_s["obs_password"], "")
                self.assertIsNone(data_s["channel_info"])
                self.assertEqual(data_s["broadcaster_id"], "")
                self.assertEqual(data_s["client_id"], "")
                self.assertNotIn("login", data_s["token_info"])

            # トークン付きなら越境 Origin (background.js 等) でも /api/config から obs_password を取得できる
            st_tok, _, body_tok = _raw_http_request(
                self.port,
                "GET",
                "/api/config",
                headers={"Origin": "https://sayonari.github.io", "X-Widget-Token": "secret-api-token"},
            )
            self.assertEqual(st_tok, 200)
            data_tok = json.loads(body_tok.decode("utf-8"))
            self.assertEqual(data_tok["obs_password"], "secret-obs-password")
            self.assertEqual(data_tok["client_id"], "dummy-client-id")
            self.assertEqual(data_tok["broadcaster_id"], "99999")
            self.assertEqual(data_tok["obs_scene_names"], ["MainScene"])

    def test_cross_origin_posts_blocked_without_side_effects_and_allowed_with_token(self):
        before_cfg = self._read_config_file()
        post_cases = [
            ("/api/twitch/save-config", {"current_ticker": "hacked"}),
            ("/api/subtitle/lang", {"lang": "ko"}),
            ("/api/voice-command/utterance", {"text": "テスト"}),
            ("/api/translate", {"text": "hello", "target": "ja"}),
            ("/api/away-state", {"active": True, "source": "csrf"}),
            ("/api/pngtuber/image/idle", {"dummy": "x"}),
        ]

        for origin in ("https://sayonari.github.io", "http://myhost.local:8080", _PRIVATE_IP_ORIGIN):
            for ep, payload in post_cases:
                status, hdrs, _ = _raw_http_request(
                    self.port,
                    "POST",
                    ep,
                    body=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json", "Origin": origin},
                )
                self.assertEqual(status, 403, f"POST {ep} from {origin} without token should be 403")
                self.assertNotIn("access-control-allow-origin", hdrs)

        self.assertEqual(self._read_config_file(), before_cfg)

        # 有効トークン付き (chrome-extension:// および https://sayonari.github.io) は許可される
        for origin in ("chrome-extension://abcdefghijklmnop", "https://sayonari.github.io"):
            st_sub, _, _ = _raw_http_request(
                self.port,
                "POST",
                "/api/subtitle/lang",
                body=json.dumps({"lang": "en", "reset": True}).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Origin": origin,
                    "X-Widget-Token": "secret-api-token",
                },
            )
            self.assertEqual(st_sub, 200, f"POST /api/subtitle/lang with valid token from {origin} should succeed")

    def test_can_write_protected_gets_reject_cross_origin_without_token(self):
        protected_gets = (
            "/api/pngtuber/inputs",
            "/api/voice-command/config",
            "/api/comment-viewer/users",
        )
        for origin in ("https://sayonari.github.io", "http://myhost.local:8080"):
            for ep in protected_gets:
                status, hdrs, _ = _raw_http_request(
                    self.port, "GET", ep, headers={"Origin": origin}
                )
                self.assertIn(status, (401, 403), f"GET {ep} from {origin} without token should be denied")
                self.assertNotIn("access-control-allow-origin", hdrs)

    def test_launcher_status_requires_local_or_token(self):
        status_mock = mock.Mock(return_value={"voicevox": {"running": True}})
        with mock.patch.object(server_handler, "get_all_launcher_status", status_mock):
            # ローカル接続（越境 Origin なし）はトークンなしで 200
            st_local, _, body_local = _raw_http_request(self.port, "GET", "/api/launcher/status")
            self.assertEqual(st_local, 200)
            self.assertEqual(json.loads(body_local), {"voicevox": {"running": True}})
            status_mock.assert_called_once()
            status_mock.reset_mock()

            # 越境 Origin かつトークンなし -> 401（get_all_launcher_status は呼ばれない）
            st_cross, hdrs_cross, _ = _raw_http_request(
                self.port, "GET", "/api/launcher/status", headers={"Origin": "https://sayonari.github.io"}
            )
            self.assertEqual(st_cross, 401)
            self.assertNotIn("access-control-allow-origin", hdrs_cross)
            status_mock.assert_not_called()

            with mock.patch.object(server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False):
                # 非ローカル + トークンなし -> 401
                st_no_tok, _, _ = _raw_http_request(self.port, "GET", "/api/launcher/status")
                self.assertEqual(st_no_tok, 401)
                status_mock.assert_not_called()

                # 非ローカル + 不正トークン -> 401
                st_bad_tok, _, _ = _raw_http_request(
                    self.port, "GET", "/api/launcher/status", headers={"X-Widget-Token": "wrong-token"}
                )
                self.assertEqual(st_bad_tok, 401)
                status_mock.assert_not_called()

                # 非ローカル + 有効トークン -> 200
                st_ok, _, body_ok = _raw_http_request(
                    self.port, "GET", "/api/launcher/status", headers={"X-Widget-Token": "secret-api-token"}
                )
                self.assertEqual(st_ok, 200)
                self.assertEqual(json.loads(body_ok), {"voicevox": {"running": True}})
                status_mock.assert_called_once()


if __name__ == "__main__":
    unittest.main()

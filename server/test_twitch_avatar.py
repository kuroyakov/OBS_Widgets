#!/usr/bin/env python3
"""Twitch アバターサーバー側解決 (Issue #106) の単体・HTTP統合テスト（すべてモック）。"""

import json
import os
import sys
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from server import handler as server_handler  # noqa: E402
from server import twitch_api  # noqa: E402


def _http_request(url, headers=None):
    req = urllib.request.Request(url, method="GET", headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


class TestTwitchAvatarUnit(unittest.TestCase):
    def setUp(self):
        twitch_api.clear_twitch_avatar_cache()

    def tearDown(self):
        twitch_api.clear_twitch_avatar_cache()

    def test_resolves_normalizes_and_caches_with_6h_ttl(self):
        now_box = {"t": 1000.0}
        calls = []

        def fake_twitch_request(endpoint, method="GET", config=None, **_kwargs):
            calls.append((endpoint, method))
            return {
                "data": [
                    {
                        "id": "123",
                        "login": "testuser",
                        "profile_image_url": "https://static-cdn.jtvnw.net/jtv_user_pictures/test.png",
                    }
                ]
            }, 200

        with mock.patch("server.twitch_api.twitch_request", side_effect=fake_twitch_request):
            res1, code1 = twitch_api.resolve_twitch_user_avatar("  TestUser  ", clock=lambda: now_box["t"])
            self.assertEqual(code1, 200)
            self.assertEqual(res1["status"], "ok")
            self.assertEqual(res1["login"], "testuser")
            self.assertTrue(res1["found"])
            self.assertFalse(res1["cached"])
            self.assertEqual(res1["avatar_url"], "https://static-cdn.jtvnw.net/jtv_user_pictures/test.png")
            self.assertEqual(calls, [("users?login=testuser", "GET")])

            # 2回目はキャッシュヒット
            now_box["t"] += 3600.0
            res2, code2 = twitch_api.resolve_twitch_user_avatar("testuser", clock=lambda: now_box["t"])
            self.assertEqual(code2, 200)
            self.assertTrue(res2["cached"])
            self.assertEqual(len(calls), 1)

            # 6時間 (21600s) 経過後は再取得
            now_box["t"] += 21600.0
            res3, code3 = twitch_api.resolve_twitch_user_avatar("testuser", clock=lambda: now_box["t"])
            self.assertEqual(code3, 200)
            self.assertFalse(res3["cached"])
            self.assertEqual(len(calls), 2)

    def test_negative_cache_10m_ttl_for_missing_user(self):
        now_box = {"t": 1000.0}
        calls = []

        def fake_twitch_request(endpoint, method="GET", **_kwargs):
            calls.append(endpoint)
            return {"data": []}, 200

        with mock.patch("server.twitch_api.twitch_request", side_effect=fake_twitch_request):
            res1, code1 = twitch_api.resolve_twitch_user_avatar("unknown_user", clock=lambda: now_box["t"])
            self.assertEqual(code1, 200)
            self.assertEqual(res1["status"], "ok")
            self.assertIsNone(res1["avatar_url"])
            self.assertFalse(res1["found"])
            self.assertFalse(res1["cached"])

            # 5分後はネガティブキャッシュヒット
            now_box["t"] += 300.0
            res2, _ = twitch_api.resolve_twitch_user_avatar("unknown_user", clock=lambda: now_box["t"])
            self.assertTrue(res2["cached"])
            self.assertFalse(res2["found"])
            self.assertEqual(len(calls), 1)

            # 10分 (600s) 経過後は再取得
            now_box["t"] += 300.0
            res3, _ = twitch_api.resolve_twitch_user_avatar("unknown_user", clock=lambda: now_box["t"])
            self.assertFalse(res3["cached"])
            self.assertEqual(len(calls), 2)

    def test_singleflight_deduplicates_concurrent_requests(self):
        entered = threading.Event()
        release = threading.Event()
        calls = []

        def slow_twitch_request(endpoint, method="GET", **_kwargs):
            calls.append(endpoint)
            entered.set()
            release.wait(timeout=3.0)
            return {"data": [{"profile_image_url": "https://static-cdn.jtvnw.net/u.png"}]}, 200

        results = []

        def worker():
            results.append(twitch_api.resolve_twitch_user_avatar("concurrent_user"))

        with mock.patch("server.twitch_api.twitch_request", side_effect=slow_twitch_request):
            t1 = threading.Thread(target=worker)
            t2 = threading.Thread(target=worker)
            t1.start()
            self.assertTrue(entered.wait(timeout=2.0))
            t2.start()
            # t2 が in-flight 待機に入る余裕を与えてから解放
            threading.Event().wait(0.05)
            release.set()
            t1.join(timeout=3.0)
            t2.join(timeout=3.0)

        self.assertEqual(len(calls), 1)
        self.assertEqual(len(results), 2)
        for body, code in results:
            self.assertEqual(code, 200)
            self.assertEqual(body["avatar_url"], "https://static-cdn.jtvnw.net/u.png")

    def test_cache_eviction_at_max_entries(self):
        with mock.patch(
            "server.twitch_api.twitch_request",
            return_value=({"data": [{"profile_image_url": "https://static-cdn.jtvnw.net/x.png"}]}, 200),
        ):
            for i in range(twitch_api._AVATAR_CACHE_MAX_ENTRIES + 5):
                twitch_api.resolve_twitch_user_avatar(f"user_{i}")
        self.assertEqual(len(twitch_api._avatar_cache), twitch_api._AVATAR_CACHE_MAX_ENTRIES)
        self.assertNotIn("user_0", twitch_api._avatar_cache)
        self.assertIn(f"user_{twitch_api._AVATAR_CACHE_MAX_ENTRIES + 4}", twitch_api._avatar_cache)

    def test_rejects_invalid_logins_without_calling_twitch(self):
        bad_logins = [
            None,
            123,
            "",
            "   ",
            "@user",
            "a&id=1",
            "../x",
            "a" * 26,
            "bad\x00user",
            "bad\nuser",
            "https://evil.example",
        ]
        with mock.patch("server.twitch_api.twitch_request") as mock_req:
            for bad in bad_logins:
                with self.subTest(login=bad):
                    body, code = twitch_api.resolve_twitch_user_avatar(bad)
                    self.assertEqual(code, 400)
                    self.assertIn("error", body)
            mock_req.assert_not_called()

    def test_rejects_non_https_avatar_url(self):
        with mock.patch(
            "server.twitch_api.twitch_request",
            return_value=({"data": [{"profile_image_url": "http://insecure.example/a.png"}]}, 200),
        ):
            body, code = twitch_api.resolve_twitch_user_avatar("someuser")
            self.assertEqual(code, 200)
            self.assertEqual(body["status"], "ok")
            self.assertTrue(body["found"])
            self.assertIsNone(body["avatar_url"])

    def test_fail_soft_on_transient_errors_and_never_caches_degraded(self):
        error_responses = [
            ({"error": "unconfigured"}, 401),
            ({"error": "rate limited"}, 429),
            ({"error": "server error"}, 503),
            ({"error": "timeout"}, 500),
        ]
        calls = []

        def fake_req(endpoint, method="GET", **_kwargs):
            calls.append(endpoint)
            if calls and len(calls) <= len(error_responses):
                return error_responses[len(calls) - 1]
            return {"data": [{"profile_image_url": "https://static-cdn.jtvnw.net/recovered.png"}]}, 200

        with mock.patch("server.twitch_api.twitch_request", side_effect=fake_req):
            for _ in error_responses:
                body, code = twitch_api.resolve_twitch_user_avatar("flaky_user")
                self.assertEqual(code, 200)
                self.assertEqual(body["status"], "degraded")
                self.assertIsNone(body["avatar_url"])
                self.assertIsNone(body["found"])
                self.assertFalse(body["cached"])
                self.assertEqual(body["reason"], "twitch_unavailable")

            # 一時エラーはキャッシュされないため、次回成功時に回復できる
            body_ok, code_ok = twitch_api.resolve_twitch_user_avatar("flaky_user")
            self.assertEqual(code_ok, 200)
            self.assertEqual(body_ok["status"], "ok")
            self.assertTrue(body_ok["found"])
            self.assertEqual(body_ok["avatar_url"], "https://static-cdn.jtvnw.net/recovered.png")


class TestTwitchAvatarHttpHandler(unittest.TestCase):
    def setUp(self):
        twitch_api.clear_twitch_avatar_cache()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), server_handler.UnifiedWidgetHandler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        twitch_api.clear_twitch_avatar_cache()

    def test_http_endpoint_validation_and_success(self):
        with mock.patch("server.twitch_api.twitch_request") as mock_req:
            # login 未指定 -> 400
            status, _, _ = _http_request(f"http://127.0.0.1:{self.port}/api/twitch/avatar")
            self.assertEqual(status, 400)
            # login 複数 -> 400
            status2, _, _ = _http_request(f"http://127.0.0.1:{self.port}/api/twitch/avatar?login=a&login=b")
            self.assertEqual(status2, 400)
            # login 形式不正 -> 400
            status3, _, _ = _http_request(f"http://127.0.0.1:{self.port}/api/twitch/avatar?login=@bad")
            self.assertEqual(status3, 400)
            mock_req.assert_not_called()

        with mock.patch(
            "server.twitch_api.twitch_request",
            return_value=({"data": [{"profile_image_url": "https://static-cdn.jtvnw.net/ok.png"}]}, 200),
        ):
            status, headers, raw = _http_request(f"http://127.0.0.1:{self.port}/api/twitch/avatar?login=ValidUser")
            self.assertEqual(status, 200)
            self.assertIn("no-store", headers.get("Cache-Control", ""))
            data = json.loads(raw.decode("utf-8"))
            self.assertEqual(data["status"], "ok")
            self.assertEqual(data["login"], "validuser")
            self.assertEqual(data["avatar_url"], "https://static-cdn.jtvnw.net/ok.png")

    def test_http_access_control_lan_and_cross_origin(self):
        with mock.patch("server.handler.get_or_create_api_token", return_value="secret-token"):
            with mock.patch(
                "server.twitch_api.twitch_request",
                return_value=({"data": [{"profile_image_url": "https://static-cdn.jtvnw.net/ok.png"}]}, 200),
            ) as mock_req:
                # Origin: null -> 403
                st_null, _, _ = _http_request(
                    f"http://127.0.0.1:{self.port}/api/twitch/avatar?login=u1",
                    headers={"Origin": "null"},
                )
                self.assertEqual(st_null, 403)

                # 越境 Origin (トークンなし) -> 403
                st_evil, _, _ = _http_request(
                    f"http://127.0.0.1:{self.port}/api/twitch/avatar?login=u1",
                    headers={"Origin": "https://evil.example.com"},
                )
                self.assertEqual(st_evil, 403)
                mock_req.assert_not_called()

                # 有効トークン付き -> 200
                st_tok, _, _ = _http_request(
                    f"http://127.0.0.1:{self.port}/api/twitch/avatar?login=u1",
                    headers={"Origin": "https://evil.example.com", "X-Widget-Token": "secret-token"},
                )
                self.assertEqual(st_tok, 200)

        # 無認証 LAN IP -> 401
        with mock.patch.object(server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False):
            with mock.patch("server.handler.get_or_create_api_token", return_value="secret-token"):
                st_lan, _, _ = _http_request(f"http://127.0.0.1:{self.port}/api/twitch/avatar?login=u2")
                self.assertEqual(st_lan, 401)


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""
Twitch トークン検証・リフレッシュ・EventSub 購読ハンドラのテスト (Issue #14)
実行: python3 server/test_twitch_api.py
"""

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from server import config as server_config  # noqa: E402
from server import handler as server_handler  # noqa: E402
from server import twitch_api  # noqa: E402


class _FakeHttpResponse:
    def __init__(self, payload_dict, status=200):
        self._body = json.dumps(payload_dict).encode("utf-8")
        self.status = status

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def _http_error(code, msg="error"):
    return urllib.error.HTTPError(
        url="https://id.twitch.tv/oauth2/validate",
        code=code,
        msg=msg,
        hdrs=None,
        fp=io.BytesIO(msg.encode("utf-8")),
    )


def _http_request(url, method="GET", body=None, headers=None):
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


class TestValidateTwitchTokenUnit(unittest.TestCase):
    def test_validate_refreshes_once_on_401_and_succeeds(self):
        state = {
            "client_id": "dummy-client-id",
            "access_token": "expired-token",
            "refresh_token": "old-refresh",
        }
        calls = []

        def fake_urlopen(req, **_kwargs):
            calls.append(req.headers.get("Authorization"))
            if len(calls) == 1:
                raise _http_error(401, "invalid access token")
            return _FakeHttpResponse({
                "client_id": "dummy-client-id",
                "login": "dummy_user",
                "user_id": "12345",
                "scopes": ["chat:read"],
                "expires_in": 3600,
            })

        def fake_refresh(_cfg):
            state["access_token"] = "fresh-token"
            state["refresh_token"] = "new-refresh"
            return True

        with mock.patch.object(twitch_api.urllib.request, "urlopen", side_effect=fake_urlopen), \
             mock.patch.object(twitch_api, "refresh_twitch_token", side_effect=fake_refresh), \
             mock.patch.object(twitch_api, "load_twitch_config", side_effect=lambda: dict(state)):
            res = twitch_api.validate_twitch_token(dict(state))

        self.assertTrue(res["valid"])
        self.assertEqual(res["user_id"], "12345")
        self.assertEqual(calls, ["OAuth expired-token", "OAuth fresh-token"])

    def test_validate_does_not_loop_when_401_persists_after_refresh(self):
        state = {
            "client_id": "dummy-client-id",
            "access_token": "expired-token",
            "refresh_token": "old-refresh",
        }
        urlopen_count = 0
        refresh_count = 0

        def fake_urlopen(_req, **_kwargs):
            nonlocal urlopen_count
            urlopen_count += 1
            raise _http_error(401, "still unauthorized")

        def fake_refresh(_cfg):
            nonlocal refresh_count
            refresh_count += 1
            state["access_token"] = "still-bad-token"
            return True

        with mock.patch.object(twitch_api.urllib.request, "urlopen", side_effect=fake_urlopen), \
             mock.patch.object(twitch_api, "refresh_twitch_token", side_effect=fake_refresh), \
             mock.patch.object(twitch_api, "load_twitch_config", side_effect=lambda: dict(state)):
            res = twitch_api.validate_twitch_token(dict(state))

        self.assertFalse(res["valid"])
        self.assertNotIn("error", res)
        self.assertEqual(refresh_count, 1)
        self.assertEqual(urlopen_count, 2)

    def test_validate_marks_network_and_5xx_failures_as_transient_error(self):
        cfg = {"access_token": "some-token", "refresh_token": "some-refresh"}

        with mock.patch.object(
            twitch_api.urllib.request,
            "urlopen",
            side_effect=urllib.error.URLError("timed out"),
        ):
            res_net = twitch_api.validate_twitch_token(cfg)
        self.assertFalse(res_net["valid"])
        self.assertIn("error", res_net)

        with mock.patch.object(
            twitch_api.urllib.request,
            "urlopen",
            side_effect=TimeoutError(),
        ):
            res_timeout = twitch_api.validate_twitch_token(cfg)
        self.assertFalse(res_timeout["valid"])
        self.assertEqual(res_timeout.get("error"), "TimeoutError")

        with mock.patch.object(
            twitch_api.urllib.request,
            "urlopen",
            side_effect=_http_error(503, "service unavailable"),
        ):
            res_503 = twitch_api.validate_twitch_token(cfg)
        self.assertFalse(res_503["valid"])
        self.assertEqual(res_503.get("error"), "HTTP 503")

    def test_refresh_twitch_token_updates_passed_config_dict(self):
        cfg = {
            "client_id": "dummy-client-id",
            "client_secret": "dummy-secret",
            "access_token": "old-access",
            "refresh_token": "old-refresh",
        }
        with mock.patch.object(
            twitch_api.urllib.request,
            "urlopen",
            return_value=_FakeHttpResponse({"access_token": "new-access", "refresh_token": "new-refresh"}),
        ), mock.patch.object(twitch_api, "save_twitch_config") as mock_save:
            ok = twitch_api.refresh_twitch_token(cfg)

        self.assertTrue(ok)
        self.assertEqual(cfg["access_token"], "new-access")
        self.assertEqual(cfg["refresh_token"], "new-refresh")
        mock_save.assert_called_once_with({
            "access_token": "new-access",
            "refresh_token": "new-refresh",
        })


class TestTwitchSubscribeAndStatusHttp(unittest.TestCase):
    def setUp(self):
        with server_handler._STATUS_VALIDATION_CACHE_LOCK:
            server_handler._STATUS_VALIDATION_CACHE["key"] = None
            server_handler._STATUS_VALIDATION_CACHE["expires_at"] = 0.0
            server_handler._STATUS_VALIDATION_CACHE["token_info"] = None
            server_handler._STATUS_VALIDATION_CACHE["channel_info"] = None
            server_handler._STATUS_VALIDATION_CACHE["broadcaster_id"] = ""
        self.state = {
            "client_id": "dummy-client-id",
            "client_secret": "dummy-client-secret",
            "access_token": "expired-token",
            "refresh_token": "old-refresh",
            "broadcaster_id": "99999",
            "channel_name": "dummy_channel",
        }
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), server_handler.UnifiedWidgetHandler)
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    def test_subscribe_passes_refreshed_config_after_validate(self):
        captured_configs = []

        def fake_validate(_cfg):
            self.state["access_token"] = "refreshed-token"
            self.state["refresh_token"] = "refreshed-refresh"
            return {"valid": True, "user_id": "99999", "scopes": [], "missing_scopes": []}

        def fake_register(_session_id, _b_id, _user_id, cfg):
            captured_configs.append(dict(cfg))
            return [{"name": "chat", "type": "channel.chat.message", "success": True, "code": 202, "error": None}]

        with mock.patch.object(server_handler, "load_twitch_config", side_effect=lambda: dict(self.state)), \
             mock.patch.object(server_handler, "validate_twitch_token", side_effect=fake_validate), \
             mock.patch.object(server_handler, "register_eventsub_subscriptions", side_effect=fake_register):
            status, body = _http_request(
                f"{self.base_url}/api/twitch/eventsub/subscribe",
                method="POST",
                body=json.dumps({"session_id": "dummy-session"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )

        self.assertEqual(status, 200)
        resp = json.loads(body.decode("utf-8"))
        self.assertEqual(resp["status"], "ok")
        self.assertEqual(len(captured_configs), 1)
        self.assertEqual(captured_configs[0]["access_token"], "refreshed-token")
        self.assertEqual(captured_configs[0]["refresh_token"], "refreshed-refresh")

    def test_subscribe_returns_502_on_transient_error_and_401_on_invalid_token(self):
        for err_val in ("timed out", ""):
            with mock.patch.object(server_handler, "load_twitch_config", side_effect=lambda: dict(self.state)), \
                 mock.patch.object(
                     server_handler,
                     "validate_twitch_token",
                     return_value={"valid": False, "error": err_val, "scopes": [], "missing_scopes": []},
                 ):
                status_502, _ = _http_request(
                    f"{self.base_url}/api/twitch/eventsub/subscribe",
                    method="POST",
                    body=json.dumps({"session_id": "dummy-session"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
            self.assertEqual(status_502, 502)

        with mock.patch.object(server_handler, "load_twitch_config", side_effect=lambda: dict(self.state)), \
             mock.patch.object(
                 server_handler,
                 "validate_twitch_token",
                 return_value={"valid": False, "scopes": [], "missing_scopes": ["chat:read"]},
             ):
            status_401, _ = _http_request(
                f"{self.base_url}/api/twitch/eventsub/subscribe",
                method="POST",
                body=json.dumps({"session_id": "dummy-session"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
        self.assertEqual(status_401, 401)

    def test_status_passes_refreshed_config_to_twitch_request(self):
        captured_configs = []

        def fake_validate(_cfg):
            self.state["access_token"] = "refreshed-token"
            return {"valid": True, "user_id": "99999", "scopes": [], "missing_scopes": []}

        def fake_twitch_request(_endpoint, _method="GET", config=None, **_kwargs):
            captured_configs.append(dict(config or {}))
            return {"data": [{"broadcaster_id": "99999"}]}, 200

        with mock.patch.object(server_handler, "load_twitch_config", side_effect=lambda: dict(self.state)), \
             mock.patch.object(server_handler, "validate_twitch_token", side_effect=fake_validate), \
             mock.patch.object(server_handler, "twitch_request", side_effect=fake_twitch_request):
            status, _ = _http_request(f"{self.base_url}/api/status")

        self.assertEqual(status, 200)
        self.assertEqual(len(captured_configs), 1)
        self.assertEqual(captured_configs[0]["access_token"], "refreshed-token")


def _reset_status_cache():
    with server_handler._STATUS_VALIDATION_CACHE_LOCK:
        server_handler._STATUS_VALIDATION_CACHE["key"] = None
        server_handler._STATUS_VALIDATION_CACHE["expires_at"] = 0.0
        server_handler._STATUS_VALIDATION_CACHE["token_info"] = None
        server_handler._STATUS_VALIDATION_CACHE["channel_info"] = None
        server_handler._STATUS_VALIDATION_CACHE["broadcaster_id"] = ""


class TestSearchTwitchCategoriesUnit(unittest.TestCase):
    def test_search_categories_returns_id_and_name_without_box_art_and_uses_default_config(self):
        state = {
            "client_id": "dummy-client-id",
            "access_token": "dummy-access-token",
            "refresh_token": "dummy-refresh-token",
        }
        seen_urls = []

        def fake_urlopen(req, **_kwargs):
            seen_urls.append(req.full_url)
            return _FakeHttpResponse({
                "data": [
                    {
                        "id": "509658",
                        "name": "Just Chatting",
                        "box_art_url": "https://static-cdn.jtvnw.net/ttv-boxart/509658-{width}x{height}.jpg",
                    },
                    {
                        "id": "518006",
                        "name": "Street Fighter 6",
                        "box_art_url": "https://static-cdn.jtvnw.net/ttv-boxart/518006-{width}x{height}.jpg",
                    },
                ]
            })

        with mock.patch.object(twitch_api, "load_twitch_config", side_effect=lambda: dict(state)) as mock_load, \
             mock.patch.object(twitch_api.urllib.request, "urlopen", side_effect=fake_urlopen):
            res, code = twitch_api.search_twitch_categories("  Street Fighter  ", first=15)

        self.assertEqual(code, 200)
        self.assertEqual(res, {
            "status": "ok",
            "categories": [
                {"id": "509658", "name": "Just Chatting"},
                {"id": "518006", "name": "Street Fighter 6"},
            ],
        })
        for cat in res["categories"]:
            self.assertEqual(set(cat.keys()), {"id", "name"})
        self.assertTrue(mock_load.called)
        self.assertEqual(len(seen_urls), 1)
        self.assertIn("https://api.twitch.tv/helix/search/categories?", seen_urls[0])
        self.assertIn("query=Street+Fighter", seen_urls[0])
        self.assertIn("first=15", seen_urls[0])

    def test_search_categories_refreshes_on_401(self):
        state = {
            "client_id": "dummy-client-id",
            "access_token": "expired-token",
            "refresh_token": "old-refresh",
        }
        auth_headers = []

        def fake_urlopen(req, **_kwargs):
            auth_headers.append(req.headers.get("Authorization"))
            if len(auth_headers) == 1:
                raise _http_error(401, "expired")
            return _FakeHttpResponse({"data": [{"id": "509658", "name": "Just Chatting"}]})

        def fake_refresh(_cfg):
            state["access_token"] = "fresh-token"
            return True

        with mock.patch.object(twitch_api, "load_twitch_config", side_effect=lambda: dict(state)), \
             mock.patch.object(twitch_api, "refresh_twitch_token", side_effect=fake_refresh), \
             mock.patch.object(twitch_api.urllib.request, "urlopen", side_effect=fake_urlopen):
            res, code = twitch_api.search_twitch_categories("chat")

        self.assertEqual(code, 200)
        self.assertEqual(res["categories"], [{"id": "509658", "name": "Just Chatting"}])
        self.assertEqual(auth_headers, ["Bearer expired-token", "Bearer fresh-token"])

    def test_search_categories_t3_validation_rejects_without_calling_twitch(self):
        with mock.patch.object(twitch_api, "twitch_request") as mock_req:
            for bad_q in (None, 123, "", "   ", "a" * 101, "abc\x00def", "abc\x1f", "abc\x7f"):
                res, code = twitch_api.search_twitch_categories(bad_q)
                self.assertEqual(code, 400)
                self.assertIn("error", res)
            for bad_first in (0, -1, 51, "20", True, False):
                res, code = twitch_api.search_twitch_categories("chat", first=bad_first)
                self.assertEqual(code, 400)
                self.assertIn("error", res)
        mock_req.assert_not_called()

    def test_search_categories_t6_error_classification(self):
        with mock.patch.object(twitch_api, "load_twitch_config", return_value={"client_id": "", "access_token": ""}):
            res_400, code_400 = twitch_api.search_twitch_categories("chat")
        self.assertEqual(code_400, 400)
        self.assertIn("error", res_400)

        with mock.patch.object(twitch_api, "twitch_request", return_value=({"error": "invalid"}, 401)):
            _, code_401 = twitch_api.search_twitch_categories("chat", config={"client_id": "c", "access_token": "t"})
        self.assertEqual(code_401, 401)

        with mock.patch.object(twitch_api, "twitch_request", return_value=({"error": "rate limit"}, 429)):
            _, code_429 = twitch_api.search_twitch_categories("chat", config={"client_id": "c", "access_token": "t"})
        self.assertEqual(code_429, 429)

        for upstream_err in (500, 502, 503):
            with mock.patch.object(twitch_api, "twitch_request", return_value=({"error": "upstream"}, upstream_err)):
                _, code_502 = twitch_api.search_twitch_categories("chat", config={"client_id": "c", "access_token": "t"})
            self.assertEqual(code_502, 502)

        with mock.patch.object(
            twitch_api.urllib.request,
            "urlopen",
            side_effect=urllib.error.URLError("network down"),
        ):
            _, code_net = twitch_api.search_twitch_categories("chat", config={"client_id": "c", "access_token": "t"})
        self.assertEqual(code_net, 502)


class TestTwitchBroadcastSettingsHttp(unittest.TestCase):
    def setUp(self):
        _reset_status_cache()
        self.state = {
            "client_id": "dummy-client-id",
            "client_secret": "dummy-client-secret",
            "access_token": "dummy-access-token",
            "refresh_token": "dummy-refresh-token",
            "broadcaster_id": "99999",
            "channel_name": "dummy_channel",
        }
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), server_handler.UnifiedWidgetHandler)
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        _reset_status_cache()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    def test_set_category_and_title_controller_compat_patterns_in_both_controller_modes(self):
        presets = {
            "sf6": {
                "game_id": "518006",
                "game_name": "Street Fighter 6",
                "default_title": "SF6 Rank Match",
            }
        }
        cases = [
            ("/api/twitch/set-category", {"preset": "sf6"}, {"game_id": "518006"}),
            ("/api/twitch/set-category", {"preset": "sf6", "update_title": True}, {"game_id": "518006", "title": "SF6 Rank Match"}),
            ("/api/twitch/set-category", {"preset": "sf6", "update_title": True, "title": "Custom Title"}, {"game_id": "518006", "title": "Custom Title"}),
            ("/api/twitch/set-category", {"preset": "sf6", "title": "   "}, {"game_id": "518006"}),
            ("/api/twitch/set-category", {"preset": "sf6", "update_title": "false"}, {"game_id": "518006"}),
            ("/api/twitch/set-category", {"game_id": "509658"}, {"game_id": "509658"}),
            ("/api/twitch/set-category", {"game_id": "509658", "title": ""}, {"game_id": "509658"}),
            ("/api/twitch/set-title", {"title": "  New Stream Title  "}, {"title": "New Stream Title"}),
            ("/api/twitch/set-category", {"game_id": "509658", "title": "Both Updated"}, {"game_id": "509658", "title": "Both Updated"}),
        ]

        for controller_enabled in (True, False):
            for path, req_body, expected_patch in cases:
                recorded_patches = []

                def fake_twitch_request(endpoint, method="GET", body=None, config=None, **_kwargs):
                    if method == "PATCH":
                        recorded_patches.append((endpoint, dict(body or {})))
                        return {"status": "success"}, 200
                    return {
                        "data": [{
                            "broadcaster_id": "99999",
                            "title": expected_patch.get("title", "Existing Title"),
                            "game_id": expected_patch.get("game_id", "509658"),
                            "game_name": "Test Category",
                        }]
                    }, 200

                with mock.patch.object(server_handler, "_CONTROLLER_ENABLED", controller_enabled), \
                     mock.patch.object(server_handler, "CATEGORY_PRESETS", presets), \
                     mock.patch.object(server_handler, "load_twitch_config", side_effect=lambda: dict(self.state)), \
                     mock.patch.object(server_handler, "twitch_request", side_effect=fake_twitch_request):
                    status, raw = _http_request(
                        f"{self.base_url}{path}",
                        method="POST",
                        body=json.dumps(req_body).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                    )

                self.assertEqual(status, 200, f"controller={controller_enabled}, path={path}, body={req_body}")
                resp = json.loads(raw.decode("utf-8"))
                self.assertEqual(resp["status"], "success")
                self.assertIn("message", resp)
                self.assertIsInstance(resp["channel_info"], dict)
                self.assertEqual(recorded_patches, [("channels?broadcaster_id=99999", expected_patch)])

    def test_set_category_and_title_work_with_empty_category_presets_default(self):
        recorded_patches = []

        def fake_twitch_request(endpoint, method="GET", body=None, **_kwargs):
            if method == "PATCH":
                recorded_patches.append(dict(body or {}))
                return {"status": "success"}, 200
            return {"data": [{"broadcaster_id": "99999", "title": "Solo Title", "game_id": "509658", "game_name": "Just Chatting"}]}, 200

        with mock.patch.object(server_handler, "_CONTROLLER_ENABLED", False), \
             mock.patch.object(server_handler, "CATEGORY_PRESETS", {}), \
             mock.patch.object(server_handler, "load_twitch_config", side_effect=lambda: dict(self.state)), \
             mock.patch.object(server_handler, "twitch_request", side_effect=fake_twitch_request):
            st1, _ = _http_request(
                f"{self.base_url}/api/twitch/set-title",
                method="POST",
                body=json.dumps({"title": "Solo Title"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            st2, _ = _http_request(
                f"{self.base_url}/api/twitch/set-category",
                method="POST",
                body=json.dumps({"game_id": "509658"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )

        self.assertEqual(st1, 200)
        self.assertEqual(st2, 200)
        self.assertEqual(recorded_patches, [{"title": "Solo Title"}, {"game_id": "509658"}])

    def test_set_category_and_title_t3_validation_rejects_without_external_calls(self):
        invalid_payloads = [
            ("/api/twitch/set-title", {"title": 123}),
            ("/api/twitch/set-title", {"title": ["bad"]}),
            ("/api/twitch/set-title", {"title": "   "}),
            ("/api/twitch/set-title", {"title": "x" * 141}),
            ("/api/twitch/set-category", {"game_id": 509658}),
            ("/api/twitch/set-category", {"game_id": ""}),
            ("/api/twitch/set-category", {"game_id": "abc"}),
            ("/api/twitch/set-category", {"game_id": "１２３"}),
            ("/api/twitch/set-category", {"preset": 123}),
            ("/api/twitch/set-category", {"preset": "unknown"}),
            ("/api/twitch/set-category", {}),
        ]
        with mock.patch.object(server_handler, "_CONTROLLER_ENABLED", False), \
             mock.patch.object(server_handler, "CATEGORY_PRESETS", {}), \
             mock.patch.object(server_handler, "twitch_request") as mock_req, \
             mock.patch.object(server_handler, "get_broadcaster_id_by_login") as mock_bid:
            for path, payload in invalid_payloads:
                status, raw = _http_request(
                    f"{self.base_url}{path}",
                    method="POST",
                    body=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
                self.assertEqual(status, 400, f"{path} {payload!r} should be 400")
                self.assertIn("error", json.loads(raw.decode("utf-8")))
        mock_req.assert_not_called()
        mock_bid.assert_not_called()

    def test_set_category_and_title_auth_and_origin_guards(self):
        token = server_handler.get_or_create_api_token()
        for path, payload in (
            ("/api/twitch/set-title", {"title": "Hello"}),
            ("/api/twitch/set-category", {"game_id": "509658"}),
        ):
            body_bytes = json.dumps(payload).encode("utf-8")
            with mock.patch.object(server_handler, "twitch_request") as mock_req:
                # 1. Origin: null -> 403
                st_null, _ = _http_request(
                    f"{self.base_url}{path}",
                    method="POST",
                    body=body_bytes,
                    headers={"Content-Type": "application/json", "Origin": "null"},
                )
                self.assertEqual(st_null, 403)

                # 2. 越境 Origin (トークンなし) -> 403
                st_cross, _ = _http_request(
                    f"{self.base_url}{path}",
                    method="POST",
                    body=body_bytes,
                    headers={"Content-Type": "application/json", "Origin": "https://sayonari.github.io"},
                )
                self.assertEqual(st_cross, 403)

                # 3. LAN 未認証 -> 401
                with mock.patch.object(server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False):
                    st_lan_unauth, _ = _http_request(
                        f"{self.base_url}{path}",
                        method="POST",
                        body=body_bytes,
                        headers={"Content-Type": "application/json"},
                    )
                self.assertEqual(st_lan_unauth, 401)
                mock_req.assert_not_called()

            # 4. LAN + 有効 X-Widget-Token -> 200 (iPad Controller 経路)
            def fake_ok(_ep, method="GET", **_kwargs):
                if method == "PATCH":
                    return {"status": "success"}, 200
                return {"data": [{"broadcaster_id": "99999", "title": "Hello", "game_id": "509658"}]}, 200

            with mock.patch.object(server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False), \
                 mock.patch.object(server_handler, "load_twitch_config", side_effect=lambda: dict(self.state)), \
                 mock.patch.object(server_handler, "twitch_request", side_effect=fake_ok):
                st_lan_token, _ = _http_request(
                    f"{self.base_url}{path}",
                    method="POST",
                    body=body_bytes,
                    headers={"Content-Type": "application/json", "X-Widget-Token": token},
                )
            self.assertEqual(st_lan_token, 200)

    def test_patch_invalidates_status_cache_reloads_config_and_supports_refresh_param(self):
        current_title = "Initial Title"
        validate_calls = 0
        get_channel_configs = []

        def fake_validate(_cfg):
            nonlocal validate_calls
            validate_calls += 1
            return {"valid": True, "user_id": "99999", "scopes": ["channel:manage:broadcast"], "missing_scopes": []}

        def fake_twitch_request(_endpoint, method="GET", body=None, config=None, **_kwargs):
            nonlocal current_title
            if method == "PATCH":
                # PATCH 中にトークン自動リフレッシュが発生したケースを模擬
                self.state["access_token"] = "refreshed-in-patch"
                current_title = body["title"]
                return {"status": "success"}, 204
            get_channel_configs.append(dict(config or {}))
            return {"data": [{"broadcaster_id": "99999", "title": current_title, "game_id": "509658", "game_name": "Just Chatting"}]}, 200

        with mock.patch.object(server_handler, "load_twitch_config", side_effect=lambda: dict(self.state)), \
             mock.patch.object(server_handler, "validate_twitch_token", side_effect=fake_validate), \
             mock.patch.object(server_handler, "twitch_request", side_effect=fake_twitch_request):
            # 1. 初回 /api/status でキャッシュ作成
            st1, b1 = _http_request(f"{self.base_url}/api/status")
            self.assertEqual(st1, 200)
            self.assertEqual(json.loads(b1.decode("utf-8"))["channel_info"]["title"], "Initial Title")
            self.assertEqual(validate_calls, 1)

            # 2. 連続 /api/status はキャッシュヒット
            st2, _ = _http_request(f"{self.base_url}/api/status")
            self.assertEqual(st2, 200)
            self.assertEqual(validate_calls, 1)

            # 3. 未認証 LAN からの ?refresh=1 はキャッシュをバイパスしない
            with mock.patch.object(server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False):
                st_lan, b_lan = _http_request(f"{self.base_url}/api/status?refresh=1")
            self.assertEqual(st_lan, 200)
            self.assertIsNone(json.loads(b_lan.decode("utf-8"))["channel_info"])
            self.assertEqual(validate_calls, 1)

            # 4. localhost からの ?refresh=1 / ?refresh=TRUE / ?refresh=Yes はキャッシュをバイパスする
            st_ref, _ = _http_request(f"{self.base_url}/api/status?refresh=1")
            self.assertEqual(st_ref, 200)
            self.assertEqual(validate_calls, 2)

            st_ref_upper, _ = _http_request(f"{self.base_url}/api/status?refresh=TRUE")
            self.assertEqual(st_ref_upper, 200)
            self.assertEqual(validate_calls, 3)

            st_ref_yes, _ = _http_request(f"{self.base_url}/api/status?refresh=Yes")
            self.assertEqual(st_ref_yes, 200)
            self.assertEqual(validate_calls, 4)

            # 5. set-title (PATCH 204) 成功でキャッシュ無効化 & 後続 GET channels が最新トークンを受け取る
            st_patch, b_patch = _http_request(
                f"{self.base_url}/api/twitch/set-title",
                method="POST",
                body=json.dumps({"title": "Updated Title"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(st_patch, 200)
            self.assertEqual(json.loads(b_patch.decode("utf-8"))["channel_info"]["title"], "Updated Title")
            self.assertEqual(get_channel_configs[-1]["access_token"], "refreshed-in-patch")

            # 6. 直後の /api/status が旧キャッシュではなく最新タイトルを返す
            st3, b3 = _http_request(f"{self.base_url}/api/status")
            self.assertEqual(st3, 200)
            self.assertEqual(json.loads(b3.decode("utf-8"))["channel_info"]["title"], "Updated Title")
            self.assertEqual(validate_calls, 5)


class TestTwitchCategoriesEndpointHttp(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), server_handler.UnifiedWidgetHandler)
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    def test_categories_endpoint_success_and_default_args(self):
        state = {"client_id": "dummy-client-id", "access_token": "secret-access-token"}
        orig_urlopen = urllib.request.urlopen
        seen_twitch_reqs = []

        def fake_urlopen(req, **kwargs):
            url = getattr(req, "full_url", str(req))
            if url.startswith("https://api.twitch.tv/"):
                seen_twitch_reqs.append((url, kwargs.get("context")))
                return _FakeHttpResponse({
                    "data": [{
                        "id": "518006",
                        "name": "Street Fighter 6",
                        "box_art_url": "https://static-cdn.jtvnw.net/ttv-boxart/518006-{width}x{height}.jpg",
                    }]
                })
            return orig_urlopen(req, **kwargs)

        with mock.patch.object(twitch_api, "load_twitch_config", return_value=state), \
             mock.patch.object(twitch_api.urllib.request, "urlopen", side_effect=fake_urlopen):
            status, body = _http_request(f"{self.base_url}/api/twitch/categories?q=Street%20Fighter&first=50")

        self.assertEqual(status, 200)
        raw_text = body.decode("utf-8")
        self.assertNotIn("secret-access-token", raw_text)
        self.assertNotIn("box_art_url", raw_text)
        self.assertEqual(json.loads(raw_text), {
            "status": "ok",
            "categories": [{"id": "518006", "name": "Street Fighter 6"}],
        })
        self.assertEqual(len(seen_twitch_reqs), 1)
        self.assertIn("search/categories?query=Street+Fighter&first=50", seen_twitch_reqs[0][0])
        self.assertIs(seen_twitch_reqs[0][1], twitch_api.SSL_CONTEXT)

    def test_categories_endpoint_t3_rejects_without_calling_search(self):
        invalid_queries = [
            "",
            "?q=",
            "?q=%20%20",
            f"?q={'a' * 101}",
            "?q=bad%00query",
            "?q=bad%1fquery",
            "?q=bad%7fquery",
            "?q=sf6&first=",
            "?q=sf6&first=0",
            "?q=sf6&first=51",
            "?q=sf6&first=abc",
            f"?q=sf6&first={urllib.parse.quote('１０')}",
            "?q=chat&q=bad%00",
            "?q=chat&q=other",
            "?q=chat&first=10&first=999",
        ]
        with mock.patch.object(server_handler, "search_twitch_categories") as mock_search:
            for qs in invalid_queries:
                status, raw = _http_request(f"{self.base_url}/api/twitch/categories{qs}")
                self.assertEqual(status, 400, f"qs={qs!r} should return 400")
                self.assertIn("error", json.loads(raw.decode("utf-8")))
        mock_search.assert_not_called()

    def test_categories_endpoint_t6_propagates_status_codes(self):
        for code in (400, 401, 429, 502):
            with mock.patch.object(
                server_handler,
                "search_twitch_categories",
                return_value=({"error": f"err-{code}"}, code),
            ):
                status, raw = _http_request(f"{self.base_url}/api/twitch/categories?q=chat")
            self.assertEqual(status, code)
            self.assertEqual(json.loads(raw.decode("utf-8"))["error"], f"err-{code}")

    def test_categories_endpoint_auth_and_origin_guards(self):
        token = server_handler.get_or_create_api_token()
        with mock.patch.object(server_handler, "search_twitch_categories") as mock_search:
            st_null, _ = _http_request(
                f"{self.base_url}/api/twitch/categories?q=chat",
                headers={"Origin": "null"},
            )
            self.assertEqual(st_null, 403)

            st_cross, _ = _http_request(
                f"{self.base_url}/api/twitch/categories?q=chat",
                headers={"Origin": "https://sayonari.github.io"},
            )
            self.assertEqual(st_cross, 403)

            with mock.patch.object(server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False):
                st_lan_unauth, _ = _http_request(f"{self.base_url}/api/twitch/categories?q=chat")
            self.assertEqual(st_lan_unauth, 401)
            mock_search.assert_not_called()

        with mock.patch.object(server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False), \
             mock.patch.object(
                 server_handler,
                 "search_twitch_categories",
                 return_value=({"status": "ok", "categories": [{"id": "1", "name": "Game"}]}, 200),
             ):
            st_lan_token, raw = _http_request(
                f"{self.base_url}/api/twitch/categories?q=chat",
                headers={"X-Widget-Token": token},
            )
        self.assertEqual(st_lan_token, 200)
        self.assertEqual(json.loads(raw.decode("utf-8"))["categories"], [{"id": "1", "name": "Game"}])


class TestTwitchCommentViewerProfileSubprocess(unittest.TestCase):
    def test_commentviewer_profile_enables_twitch_settings_and_keeps_controller_404(self):
        env = os.environ.copy()
        env["OBS_WIDGETS_SERVER_PROFILE"] = "commentviewer"
        script = r"""
import json, threading, urllib.error, urllib.request
from http.server import ThreadingHTTPServer
from server import handler

srv = ThreadingHTTPServer(("127.0.0.1", 0), handler.UnifiedWidgetHandler)
port = srv.server_address[1]
t = threading.Thread(target=srv.serve_forever, daemon=True)
t.start()

def req(path, method="GET", body=None):
    headers = {"Content-Type": "application/json"} if body is not None else {}
    r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(r, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))

res = {
    "controller_enabled": handler._CONTROLLER_ENABLED,
    "set_title": req("/api/twitch/set-title", "POST", b'{"title":" "}'),
    "set_category": req("/api/twitch/set-category", "POST", b'{"game_id":"abc"}'),
    "launcher_status": req("/api/launcher/status"),
    "heartbeat": req("/api/heartbeat"),
    "launcher_action_other": req("/api/launcher/action", "POST", b'{"action":"restart"}'),
    "launcher_action_ready": req("/api/launcher/action", "POST", b'{"action":"page_ready"}'),
}
srv.shutdown()
srv.server_close()
print(json.dumps(res))
"""
        proc = subprocess.run(
            [sys.executable, "-c", script],
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
        data = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertFalse(data["controller_enabled"])
        # ゲート撤去により 404 ではなく T3 検証の 400 が返ること
        self.assertEqual(data["set_title"][0], 400)
        self.assertEqual(data["set_category"][0], 400)
        # Controller 固有 API は引き続き 404（page_ready のみ 200）
        self.assertEqual(data["launcher_status"][0], 404)
        self.assertEqual(data["heartbeat"][0], 404)
        self.assertEqual(data["launcher_action_other"][0], 404)
        self.assertEqual(data["launcher_action_ready"][0], 200)


class TestSettingsJsTwitchUi(unittest.TestCase):
    def test_settings_js_twitch_generation_error_and_minimal_status_guards(self):
        if shutil.which("node") is None:
            self.skipTest("node not available")

        script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');
const code = fs.readFileSync('CommentViewer/js/settings.js', 'utf8');

function createHarness(initialStatusHandler) {
  const elements = new Map();
  function makeEl(id) {
    const classes = new Set();
    const listeners = {};
    const children = [];
    let textVal = '';
    const el = {
      id,
      value: '',
      disabled: false,
      checked: false,
      style: {},
      dataset: {},
      selectedIndex: 0,
      options: children,
      get textContent() { return textVal; },
      set textContent(v) {
        textVal = String(v ?? '');
        if (textVal === '') children.length = 0;
      },
      classList: {
        add: (...cs) => cs.forEach((c) => classes.add(c)),
        remove: (...cs) => cs.forEach((c) => classes.delete(c)),
        toggle: (c, force) => {
          const on = force !== undefined ? Boolean(force) : !classes.has(c);
          if (on) classes.add(c); else classes.delete(c);
          return on;
        },
        contains: (c) => classes.has(c),
      },
      appendChild: (child) => {
        children.push(child);
        return child;
      },
      addEventListener: (type, fn) => {
        if (!listeners[type]) listeners[type] = [];
        listeners[type].push(fn);
      },
      dispatch: async (type, ev) => {
        const eventObj = Object.assign({ preventDefault: () => {} }, ev || {});
        for (const fn of (listeners[type] || [])) {
          await fn(eventObj);
        }
      },
    };
    return el;
  }

  function getEl(id) {
    if (!elements.has(id)) elements.set(id, makeEl(id));
    return elements.get(id);
  }

  const channels = {};
  class FakeBroadcastChannel {
    constructor(name) {
      this.name = name;
      this.onmessage = null;
      channels[name] = this;
    }
    postMessage() {}
  }

  let authFetchImpl = initialStatusHandler;
  const ctx = {
    URL,
    Date,
    Number,
    Boolean,
    String,
    Array,
    Object,
    Math,
    Promise,
    encodeURIComponent,
    setTimeout,
    clearTimeout,
    setInterval: () => 0,
    clearInterval: () => {},
    BroadcastChannel: FakeBroadcastChannel,
    localStorage: { getItem: () => '', setItem: () => {}, removeItem: () => {} },
    location: { protocol: 'http:', hostname: 'localhost', origin: 'http://localhost:8080', href: 'http://localhost:8080/CommentViewer/settings.html' },
    document: {
      activeElement: null,
      getElementById: getEl,
      querySelectorAll: () => [],
      createElement: () => makeEl('dyn'),
    },
    fetch: async () => ({ ok: true, status: 200, json: async () => ({}) }),
    authFetch: async (url, opts) => authFetchImpl(url, opts),
    open: () => {},
  };
  ctx.window = ctx;
  vm.runInNewContext(code, ctx);
  return {
    ctx,
    getEl,
    channels,
    setAuthFetch: (fn) => { authFetchImpl = fn; },
    flush: () => new Promise((r) => setTimeout(r, 0)),
  };
}

(async () => {
  // (1) T1: res.json() 遅延解決による古い検索結果上書き防止 + バリデーションエラー時の世代無効化 + textContent XSS 防止
  {
    let callIdx = 0;
    let resolveDelayedJson;
    const h = createHarness(async (url) => {
      if (url.startsWith('/api/status')) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            status: 'ok',
            configured: true,
            channel_info: { title: 'Init', game_name: 'Just Chatting', game_id: '509658' },
            token_info: { valid: true, login: 'tester', missing_scopes: [] },
          }),
        };
      }
      return { ok: true, status: 200, json: async () => ({}) };
    });
    await h.flush();

    h.setAuthFetch(async (url) => {
      if (url.startsWith('/api/twitch/categories')) {
        callIdx += 1;
        if (callIdx === 1) {
          return {
            ok: true,
            status: 200,
            json: () => new Promise((resolve) => { resolveDelayedJson = resolve; }),
          };
        }
        return {
          ok: true,
          status: 200,
          json: async () => ({
            status: 'ok',
            categories: [{ id: '200', name: '<img src=x onerror=alert(1)>' }],
          }),
        };
      }
      return { ok: true, status: 200, json: async () => ({}) };
    });

    const qInput = h.getEl('inp-twitch-category-query');
    const searchBtn = h.getEl('btn-twitch-category-search');
    const sel = h.getEl('sel-twitch-category');

    qInput.value = 'old';
    const p1 = searchBtn.dispatch('click');
    await h.flush();
    qInput.value = 'new';
    await searchBtn.dispatch('click');
    await h.flush();

    assert.strictEqual(sel.options.length, 1);
    assert.strictEqual(sel.options[0].value, '200');
    assert.strictEqual(sel.options[0].textContent, '<img src=x onerror=alert(1)>');

    // 1回目の遅延 res.json() が後から解決しても上書きされないこと
    resolveDelayedJson({ status: 'ok', categories: [{ id: '100', name: 'Stale Old Game' }] });
    await p1;
    await h.flush();
    assert.strictEqual(sel.options.length, 1);
    assert.strictEqual(sel.options[0].textContent, '<img src=x onerror=alert(1)>');

    // バリデーションエラー時に進行中の先行検索結果を無効化すること
    let resolvePendingJson;
    h.setAuthFetch(async () => ({
      ok: true,
      status: 200,
      json: () => new Promise((resolve) => { resolvePendingJson = resolve; }),
    }));
    qInput.value = 'pending';
    const p3 = searchBtn.dispatch('click');
    await h.flush();
    qInput.value = '   ';
    await searchBtn.dispatch('click');
    assert.strictEqual(h.getEl('twitch-channel-error-box').classList.contains('visible'), true);
    resolvePendingJson({ status: 'ok', categories: [{ id: '300', name: 'Should Be Ignored' }] });
    await p3;
    await h.flush();
    assert.strictEqual(sel.options[0].textContent, '<img src=x onerror=alert(1)>');
    assert.strictEqual(h.getEl('twitch-channel-error-box').classList.contains('visible'), true);
  }

  // (2) T4/T6: 初期ロードのサイレント維持 vs loadTwitchStatus(true) 手動再取得失敗時のエラー明示
  {
    const hSilent = createHarness(async (url) => {
      if (url.startsWith('/api/status')) throw new Error('offline on init');
      return { ok: true, status: 200, json: async () => ({}) };
    });
    await hSilent.flush();
    assert.strictEqual(hSilent.getEl('twitch-channel-error-box').classList.contains('visible'), false);

    const hManual = createHarness(async (url) => {
      if (url.startsWith('/api/status')) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            status: 'ok',
            configured: true,
            channel_info: { title: 'OK', game_name: 'Chat', game_id: '509658' },
            token_info: { valid: true, login: 'tester', missing_scopes: [] },
          }),
        };
      }
      return { ok: true, status: 200, json: async () => ({}) };
    });
    await hManual.flush();
    assert.strictEqual(hManual.getEl('twitch-channel-controls').style.display, 'flex');

    hManual.setAuthFetch(async () => { throw new Error('network down'); });
    await hManual.getEl('btn-twitch-refresh').dispatch('click');
    await hManual.flush();
    assert.strictEqual(hManual.getEl('twitch-channel-error-box').classList.contains('visible'), true);
    assert.ok(hManual.getEl('lbl-twitch-channel-error').textContent.includes('network down'));
    assert.ok(hManual.getEl('hud-log').textContent.includes('再取得エラー'));

    // BroadcastChannel 経由の loadTwitchStatus(true) で HTTP 502 を返した場合もエラー表示
    hManual.setAuthFetch(async () => ({ ok: false, status: 502, json: async () => ({}) }));
    hManual.channels['obs_widgets_twitch_auth_v1'].onmessage({ data: { type: 'auth_updated' } });
    await hManual.flush();
    assert.strictEqual(hManual.getEl('twitch-channel-error-box').classList.contains('visible'), true);
    assert.ok(hManual.getEl('lbl-twitch-channel-error').textContent.includes('HTTP 502'));
  }

  // (3) T3/T4: 未認証 LAN の最小化 /api/status (HTTP 200, missing_scopes 省略) でコントロール非表示
  {
    const hMin = createHarness(async (url) => {
      if (url.startsWith('/api/status')) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            status: 'ok',
            configured: true,
            channel_info: null,
            token_info: { valid: true },
          }),
        };
      }
      return { ok: true, status: 200, json: async () => ({}) };
    });
    await hMin.flush();
    assert.ok(hMin.getEl('lbl-twitch-auth-status').textContent.includes('API トークンが必要です'));
    assert.strictEqual(hMin.getEl('twitch-channel-controls').style.display, 'none');
    assert.strictEqual(hMin.getEl('btn-twitch-auth').style.display, 'none');
  }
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


class TestOptionalPinnedCommentScopesAndChatApis(unittest.TestCase):
    def test_optional_scopes_separated_from_required_scopes_and_connection_test_preserved(self):
        from server import config as server_config

        self.assertEqual(
            list(server_config.OPTIONAL_PINNED_COMMENT_SCOPES),
            ["user:write:chat", "moderator:manage:chat_messages"],
        )
        for opt_scope in server_config.OPTIONAL_PINNED_COMMENT_SCOPES:
            self.assertNotIn(opt_scope, server_config.REQUIRED_SCOPES)

        # 既存利用者のトークン（REQUIRED_SCOPES のみ・任意スコープなし）
        existing_scopes = list(server_config.REQUIRED_SCOPES)
        cfg = {
            "client_id": "cid-1",
            "access_token": "tok-existing",
        }
        with mock.patch.object(
            twitch_api.urllib.request,
            "urlopen",
            return_value=_FakeHttpResponse({
                "client_id": "cid-1",
                "login": "streamer",
                "user_id": "1001",
                "scopes": existing_scopes,
                "expires_in": 3600,
            }),
        ):
            val = twitch_api.validate_twitch_token(cfg)
            self.assertTrue(val["valid"])
            self.assertEqual(val["missing_scopes"], [])
            self.assertEqual(
                val["missing_optional_scopes"],
                ["user:write:chat", "moderator:manage:chat_messages"],
            )
            self.assertFalse(val["pinned_comment_authorized"])

            # 既存の接続テストは missing_scopes のみを参照し ok=True を維持すること
            conn = twitch_api.test_twitch_connection(cfg, validate_fn=lambda _c: val)
            self.assertTrue(conn["ok"])
            self.assertEqual(conn["missing_scopes"], [])

        # 全スコープ付与時は pinned_comment_authorized=True
        full_scopes = existing_scopes + list(server_config.OPTIONAL_PINNED_COMMENT_SCOPES)
        with mock.patch.object(
            twitch_api.urllib.request,
            "urlopen",
            return_value=_FakeHttpResponse({
                "client_id": "cid-1",
                "login": "streamer",
                "user_id": "1001",
                "scopes": full_scopes,
                "expires_in": 3600,
            }),
        ):
            val_full = twitch_api.validate_twitch_token(cfg)
            self.assertTrue(val_full["valid"])
            self.assertEqual(val_full["missing_scopes"], [])
            self.assertEqual(val_full["missing_optional_scopes"], [])
            self.assertTrue(val_full["pinned_comment_authorized"])

    def test_chat_message_and_pins_api_helpers(self):
        captured = []

        def fake_req(endpoint, method="GET", body=None, config=None):
            captured.append((method, endpoint, body))
            return {"data": [{"message_id": "m-1", "is_sent": True, "drop_reason": None}]}, 200

        # send_twitch_chat_message: POST chat/messages, pin キーを含めない
        data, code = twitch_api.send_twitch_chat_message("123", "123", "  テスト本文 {title}  ", twitch_req_fn=fake_req)
        self.assertEqual(code, 200)
        self.assertEqual(captured[-1][0], "POST")
        self.assertEqual(captured[-1][1], "chat/messages")
        self.assertEqual(captured[-1][2], {
            "broadcaster_id": "123",
            "sender_id": "123",
            "message": "テスト本文 {title}",
        })
        self.assertNotIn("pin", captured[-1][2])

        # 改行・制御文字・500 文字超は外部呼出せず 400
        before_len = len(captured)
        for bad_msg in ("", "   ", "line1\nline2", "trail\r", "a" * 501):
            _, bad_code = twitch_api.send_twitch_chat_message("123", "123", bad_msg, twitch_req_fn=fake_req)
            self.assertEqual(bad_code, 400)
        self.assertEqual(len(captured), before_len)

        # pin_twitch_chat_message: PUT chat/pins, クエリパラメータのみ, duration_seconds 省略
        _, pin_code = twitch_api.pin_twitch_chat_message("123", "123", "msg-abc", twitch_req_fn=fake_req)
        self.assertEqual(pin_code, 200)
        self.assertEqual(captured[-1][0], "PUT")
        self.assertIsNone(captured[-1][2])
        ep = captured[-1][1]
        self.assertTrue(ep.startswith("chat/pins?"))
        qs = urllib.parse.parse_qs(ep.split("?", 1)[1])
        self.assertEqual(qs, {
            "broadcaster_id": ["123"],
            "moderator_id": ["123"],
            "message_id": ["msg-abc"],
        })
        self.assertNotIn("duration_seconds", qs)

        # get_twitch_pinned_message: GET chat/pins
        _, get_code = twitch_api.get_twitch_pinned_message("123", "123", twitch_req_fn=fake_req)
        self.assertEqual(get_code, 200)
        self.assertEqual(captured[-1][0], "GET")
        qs_get = urllib.parse.parse_qs(captured[-1][1].split("?", 1)[1])
        self.assertEqual(qs_get, {"broadcaster_id": ["123"], "moderator_id": ["123"]})


class TestSaveConfigValidationBehavior(unittest.TestCase):
    """Issue #225: POST /api/twitch/save-config の不要な validate_twitch_token 通信・2回目保存を抑止。"""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cfg_path = os.path.join(self.tmpdir.name, "twitch_config.json")
        self._write_cfg({
            "client_id": "cid-1",
            "client_secret": "csec-1",
            "access_token": "tok-1",
            "refresh_token": "rtok-1",
            "broadcaster_id": "99999",
            "channel_name": "streamer",
            "current_ticker": "initial",
            "api_token": "secret-api-token",
        })
        self.patchers = [
            mock.patch.object(server_config, "CONFIG_FILE", self.cfg_path),
            mock.patch.object(server_handler, "get_or_create_api_token", return_value="secret-api-token"),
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
        self.thread.join(timeout=3)
        for p in reversed(self.patchers):
            p.stop()
        server_config._CONFIG_CACHE["key"] = None
        server_config._CONFIG_CACHE["value"] = None
        self.tmpdir.cleanup()

    def _write_cfg(self, data):
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(data, f)

    def _post_save_config(self, payload, headers=None):
        req_headers = {"Content-Type": "application/json"}
        if headers:
            req_headers.update(headers)
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/twitch/save-config",
            data=json.dumps(payload).encode("utf-8"),
            headers=req_headers,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_local_config_save_skips_external_validation_even_without_broadcaster_id(self):
        self._write_cfg({
            "client_id": "cid-1",
            "access_token": "expired-tok",
            "broadcaster_id": "",
            "channel_name": "streamer",
            "current_ticker": "initial",
            "api_token": "secret-api-token",
        })
        real_save = server_handler.save_twitch_config
        with (
            mock.patch.object(server_handler, "validate_twitch_token") as mock_validate,
            mock.patch.object(server_handler, "get_broadcaster_id_by_login") as mock_get_bid,
            mock.patch.object(server_handler, "save_twitch_config", wraps=real_save) as mock_save,
        ):
            st, body = self._post_save_config({"current_ticker": "updated ticker"})
        self.assertEqual(st, 200)
        self.assertEqual(body["status"], "saved")
        self.assertEqual(body["token_info"], {"skipped": True})
        mock_validate.assert_not_called()
        mock_get_bid.assert_not_called()
        self.assertEqual(mock_save.call_count, 1)

    def test_twitch_key_save_validates_and_skips_second_write_when_broadcaster_id_unchanged(self):
        real_save = server_handler.save_twitch_config
        for key, value in (
            ("access_token", "tok-2"),
            ("refresh_token", "rtok-2"),
            ("client_id", "cid-2"),
            ("client_secret", "csec-2"),
            ("broadcaster_id", "99999"),
            ("channel_name", "streamer2"),
        ):
            with self.subTest(key=key):
                with (
                    mock.patch.object(
                        server_handler,
                        "validate_twitch_token",
                        return_value={"valid": True, "user_id": "99999", "login": "streamer"},
                    ) as mock_validate,
                    mock.patch.object(server_handler, "save_twitch_config", wraps=real_save) as mock_save,
                ):
                    st, body = self._post_save_config({key: value})
                self.assertEqual(st, 200)
                self.assertEqual(body["broadcaster_id"], "99999")
                self.assertTrue(body["token_info"]["valid"])
                self.assertGreaterEqual(mock_validate.call_count, 1)
                self.assertEqual(mock_save.call_count, 1, f"unexpected 2nd save for key={key}")

    def test_twitch_key_save_writes_second_time_only_when_broadcaster_id_changes(self):
        real_save = server_handler.save_twitch_config
        with (
            mock.patch.object(
                server_handler,
                "validate_twitch_token",
                return_value={"valid": True, "user_id": "88888", "login": "new_streamer"},
            ) as mock_validate,
            mock.patch.object(server_handler, "save_twitch_config", wraps=real_save) as mock_save,
        ):
            st, body = self._post_save_config({"client_secret": "csec-new"})
        self.assertEqual(st, 200)
        self.assertEqual(body["broadcaster_id"], "88888")
        mock_validate.assert_called_once()
        self.assertEqual(mock_save.call_count, 2)
        self.assertEqual(mock_save.call_args_list[1].args[0], {"broadcaster_id": "88888"})

    def test_oauth_state_save_reuses_single_validate_call(self):
        real_save = server_handler.save_twitch_config
        state = server_handler._issue_oauth_state()
        with (
            mock.patch.object(
                server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False
            ),
            mock.patch.object(
                server_handler,
                "validate_twitch_token",
                return_value={"valid": True, "user_id": "99999", "login": "streamer"},
            ) as mock_validate,
            mock.patch.object(server_handler, "save_twitch_config", wraps=real_save) as mock_save,
        ):
            st, body = self._post_save_config({"oauth_state": state, "access_token": "tok-oauth"})
        self.assertEqual(st, 200)
        self.assertEqual(body["status"], "saved")
        self.assertEqual(body["broadcaster_id"], "99999")
        self.assertTrue(body["token_info"]["valid"])
        mock_validate.assert_called_once()
        self.assertEqual(mock_save.call_count, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)

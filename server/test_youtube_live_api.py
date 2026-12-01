#!/usr/bin/env python3
"""
YouTube Live 枠作成 API (server/youtube_live_api.py + server/handler.py) のテスト:
- クライアント資格情報 (web / installed) の読み込み・プレースホルダ拒否・破損耐性
- 状態ファイル (0o600 / アトミック保存 / 破損退避 / access_token 非保存)
- 単一有効化スイッチ (未設定・未認可・要再認可時は外部 API 未呼出)
- OAuth 2.0 認可 URL・固定リダイレクト URI・独立 state・チャンネル一致チェック (T9 準拠)
- メモリキャッシュと 60 秒マージンリフレッシュ・401 時 1 回リトライ・恒久失効時の状態保全
- 永続ストリーム (liveStreams.insert) の初回のみ作成＆再利用
- 枠作成 (liveBroadcasts.insert -> liveBroadcasts.bind) と T3 入力境界検証
- T6 エラー分類 (auth_expired / quota_exceeded / invalid_input / other)
- 本番デフォルト定数経路 (T7) および HTTP 境界 (_can_write + Origin 保護 + 秘密情報非露出)
"""

import http.client
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.parse
from http.server import ThreadingHTTPServer
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from server import config as server_config  # noqa: E402
from server import handler as server_handler  # noqa: E402
from server import youtube_live_api as yt_api  # noqa: E402


def _make_web_client_secret(redirect_uris=None):
    if redirect_uris is None:
        redirect_uris = [yt_api.YOUTUBE_REDIRECT_URI]
    return {
        "web": {
            "client_id": "test-web-client-id",
            "client_secret": "test-web-client-secret",
            "redirect_uris": redirect_uris,
        }
    }


def _make_installed_client_secret():
    return {
        "installed": {
            "client_id": "test-installed-client-id",
            "client_secret": "test-installed-client-secret",
            "redirect_uris": ["http://localhost"],
        }
    }


def _raw_http_request(port, method, path, body=b"", headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        req_headers = dict(headers or {})
        conn.putrequest(method, path)
        for k, v in req_headers.items():
            conn.putheader(k, v)
        if body is not None and "Content-Length" not in {k.title() for k in req_headers}:
            conn.putheader("Content-Length", str(len(body)))
        conn.endheaders(body or b"")
        resp = conn.getresponse()
        raw_body = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, resp_headers, raw_body
    finally:
        conn.close()


class _RecordingTransport:
    """テスト用の Google / YouTube API モックトランスポート。"""

    def __init__(self, handler_fn):
        self._handler = handler_fn
        self.calls = []

    def __call__(self, url, method="GET", headers=None, body_bytes=None, timeout=10):
        self.calls.append({
            "url": url,
            "method": method,
            "headers": dict(headers or {}),
            "body_bytes": body_bytes,
            "timeout": timeout,
        })
        return self._handler(url, method, headers or {}, body_bytes, len(self.calls))


class TestYouTubeLiveApiUnit(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.secret_path = os.path.join(self.tmpdir.name, "youtube_api_client_secret.json")
        self.state_path = os.path.join(self.tmpdir.name, "youtube_api_state.json")
        self.twitch_cfg_path = os.path.join(self.tmpdir.name, "twitch_config.json")
        with open(self.twitch_cfg_path, "w", encoding="utf-8") as f:
            json.dump({"youtube_handle": "@your_channel", "api_token": "test-api-token"}, f)
        self.patch_cfg = mock.patch.object(server_config, "CONFIG_FILE", self.twitch_cfg_path)
        self.patch_cfg.start()
        server_config._CONFIG_CACHE["key"] = None
        server_config._CONFIG_CACHE["value"] = None
        yt_api._clear_token_cache()

    def tearDown(self):
        yt_api._clear_token_cache()
        self.patch_cfg.stop()
        server_config._CONFIG_CACHE["key"] = None
        server_config._CONFIG_CACHE["value"] = None
        self.tmpdir.cleanup()

    def _write_secret(self, obj):
        with open(self.secret_path, "w", encoding="utf-8") as f:
            json.dump(obj, f)

    def _write_state(self, obj):
        with open(self.state_path, "w", encoding="utf-8") as f:
            json.dump(obj, f)

    def _read_state_raw(self):
        with open(self.state_path, "r", encoding="utf-8") as f:
            return json.load(f)

    def test_import_has_no_network_side_effects_in_subprocess(self):
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import server.youtube_live_api as m, server.handler as h; "
                "assert hasattr(m, 'get_youtube_live_status'); "
                "assert h._YOUTUBE_LIVE_API_ENABLED is True",
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_unconfigured_state_is_inactive_and_never_calls_api(self):
        called = []
        transport = _RecordingTransport(lambda *args: called.append(args) or (200, b"{}"))

        st = yt_api.get_youtube_live_status(
            client_secret_file=self.secret_path,
            state_file=self.state_path,
        )
        self.assertEqual(st["state"], "unconfigured")
        self.assertFalse(st["active"])
        self.assertFalse(st["client_secret_configured"])

        for fn in (
            lambda: yt_api.ensure_reusable_stream(
                client_secret_file=self.secret_path, state_file=self.state_path, transport=transport
            ),
            lambda: yt_api.create_and_bind_broadcast(
                "配信タイトル",
                client_secret_file=self.secret_path,
                state_file=self.state_path,
                transport=transport,
            ),
            lambda: yt_api.refresh_access_token(
                client_secret_file=self.secret_path, state_file=self.state_path, transport=transport
            ),
            lambda: yt_api.get_stream_credentials(
                client_secret_file=self.secret_path, state_file=self.state_path
            ),
        ):
            with self.assertRaises(yt_api.YouTubeLiveApiError):
                fn()

        self.assertEqual(transport.calls, [])
        self.assertFalse(os.path.exists(self.state_path))

    def test_client_secret_supports_web_installed_and_rejects_placeholders_and_corrupt(self):
        # 1. installed 形式
        self._write_secret(_make_installed_client_secret())
        info = yt_api.inspect_client_secret(self.secret_path)
        self.assertTrue(info["configured"])
        self.assertEqual(info["client_type"], "installed")
        self.assertFalse(info["redirect_uri_warning"])

        # 2. web 形式で redirect_uris に固定 URI がない場合は補助警告
        self._write_secret(_make_web_client_secret(redirect_uris=["http://localhost:9999/other"]))
        info = yt_api.inspect_client_secret(self.secret_path)
        self.assertTrue(info["configured"])
        self.assertEqual(info["client_type"], "web")
        self.assertTrue(info["redirect_uri_warning"])

        # 3. プレースホルダ拒否
        self._write_secret({"web": {"client_id": "YOUR_CLIENT_ID", "client_secret": "real"}})
        self.assertFalse(yt_api.inspect_client_secret(self.secret_path)["configured"])

        # 4. 非 UTF-8 / 不正 JSON / 非 dict 拒否
        with open(self.secret_path, "wb") as f:
            f.write(b"\xff\xfe\x00\x00invalid")
        self.assertFalse(yt_api.inspect_client_secret(self.secret_path)["configured"])

        with open(self.secret_path, "w", encoding="utf-8") as f:
            f.write('["not-a-dict"]')
        self.assertFalse(yt_api.inspect_client_secret(self.secret_path)["configured"])

    def test_corrupt_state_file_is_backed_up_and_falls_back_safely(self):
        self._write_secret(_make_web_client_secret())
        with open(self.state_path, "wb") as f:
            f.write(b"\x80\x81{broken-json")

        st = yt_api.get_youtube_live_status(
            client_secret_file=self.secret_path,
            state_file=self.state_path,
        )
        self.assertEqual(st["state"], "unauthorized")
        self.assertFalse(st["active"])
        self.assertTrue(os.path.isfile(self.state_path + ".corrupt"))
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(os.stat(self.state_path + ".corrupt").st_mode), 0o600)

        # 別の破損内容なら時刻付き退避ファイルを追加作成（同じ破損内容の再読み込みでは増殖しない）
        with open(self.state_path, "w", encoding="utf-8") as f:
            f.write('["array-root"]')
        st2 = yt_api.get_youtube_live_status(
            client_secret_file=self.secret_path,
            state_file=self.state_path,
        )
        self.assertEqual(st2["state"], "unauthorized")
        corrupt_files_before = sorted(
            n for n in os.listdir(self.tmpdir.name) if n.startswith("youtube_api_state.json.corrupt")
        )
        self.assertEqual(len(corrupt_files_before), 2)

        st3 = yt_api.get_youtube_live_status(
            client_secret_file=self.secret_path,
            state_file=self.state_path,
        )
        self.assertEqual(st3["state"], "unauthorized")
        corrupt_files_after = sorted(
            n for n in os.listdir(self.tmpdir.name) if n.startswith("youtube_api_state.json.corrupt")
        )
        self.assertEqual(corrupt_files_after, corrupt_files_before)

    def test_reauth_required_strict_boolean_parsing(self):
        self._write_secret(_make_web_client_secret())
        self._write_state({
            "refresh_token": "ref-1",
            "channel_id": "UC123",
            "reauth_required": "false",
        })
        loaded = yt_api.load_youtube_api_state(self.state_path)
        self.assertIs(loaded["reauth_required"], False)
        st = yt_api.get_youtube_live_status(
            client_secret_file=self.secret_path, state_file=self.state_path
        )
        self.assertEqual(st["state"], "authorized")
        self.assertTrue(st["active"])

    def test_refresh_token_fallback_only_same_channel_non_reauth(self):
        self._write_secret(_make_web_client_secret())
        self._write_state({
            "refresh_token": "old-ref-ch-a",
            "channel_id": "UC_CH_A",
            "channel_title": "Channel A",
            "reauth_required": False,
            "reusable_stream": {
                "stream_id": "str-a",
                "rtmps_url": "rtmps://a.rtmp.youtube.com/live2",
                "stream_key": "key-a",
            },
        })

        def make_no_refresh_transport(ch_id, title):
            def _fn(url, method="GET", headers=None, body_bytes=None, timeout=10):
                if url == yt_api.GOOGLE_TOKEN_URL:
                    return 200, json.dumps({"access_token": "acc-no-ref", "expires_in": 3600}).encode("utf-8")
                return 200, json.dumps({
                    "items": [{"id": ch_id, "snippet": {"title": title}}]
                }).encode("utf-8")
            return _RecordingTransport(_fn)

        # 1. 別チャンネル (UC_CH_B) へ切替時に new_refresh_token が無ければ拒否し、旧状態を保全
        with self.assertRaises(yt_api.YouTubeLiveApiError) as cm_switch:
            yt_api.exchange_authorization_code(
                "code-switch",
                client_secret_file=self.secret_path,
                state_file=self.state_path,
                configured_youtube_handle="",
                transport=make_no_refresh_transport("UC_CH_B", "Channel B"),
            )
        self.assertEqual(cm_switch.exception.reason, "missing_refresh_token")
        raw_after_switch = self._read_state_raw()
        self.assertEqual(raw_after_switch["channel_id"], "UC_CH_A")
        self.assertEqual(raw_after_switch["refresh_token"], "old-ref-ch-a")
        self.assertEqual(raw_after_switch["reusable_stream"]["stream_id"], "str-a")

        # 2. 同一チャンネルかつ reauth_required=False なら既存 refresh_token を再利用して成功
        st_same = yt_api.exchange_authorization_code(
            "code-same",
            client_secret_file=self.secret_path,
            state_file=self.state_path,
            configured_youtube_handle="",
            transport=make_no_refresh_transport("UC_CH_A", "Channel A"),
        )
        self.assertEqual(st_same["state"], "authorized")
        self.assertEqual(self._read_state_raw()["refresh_token"], "old-ref-ch-a")

        # 3. reauth_required=True からの復帰で new_refresh_token が無ければ拒否し、reauth_required=True のまま保持
        self._write_state({
            "refresh_token": "revoked-ref",
            "channel_id": "UC_CH_A",
            "channel_title": "Channel A",
            "reauth_required": True,
            "reauth_reason": "invalid_grant",
            "reusable_stream": {
                "stream_id": "str-a",
                "rtmps_url": "rtmps://a.rtmp.youtube.com/live2",
                "stream_key": "key-a",
            },
        })
        with self.assertRaises(yt_api.YouTubeLiveApiError) as cm_reauth:
            yt_api.exchange_authorization_code(
                "code-reauth",
                client_secret_file=self.secret_path,
                state_file=self.state_path,
                configured_youtube_handle="",
                transport=make_no_refresh_transport("UC_CH_A", "Channel A"),
            )
        self.assertEqual(cm_reauth.exception.reason, "missing_refresh_token")
        raw_after_reauth = self._read_state_raw()
        self.assertIs(raw_after_reauth["reauth_required"], True)
        self.assertEqual(raw_after_reauth["refresh_token"], "revoked-ref")

    def test_residual_state_hidden_under_unconfigured_and_unauthorized_and_disk_preserved(self):
        residual_state = {
            "refresh_token": "res-refresh",
            "channel_id": "UC_RES",
            "channel_title": "ResidualCh",
            "reauth_required": False,
            "reusable_stream": {
                "stream_id": "res-stream-1",
                "title": "Residual Stream",
                "rtmps_url": "rtmps://a.rtmp.youtube.com/live2",
                "stream_key": "res-key-1",
            },
            "last_broadcast": {
                "broadcast_id": "res-bc-1",
                "title": "Residual Broadcast",
                "privacy_status": "public",
                "watch_url": "https://www.youtube.com/watch?v=res-bc-1",
            },
        }
        # 1. unconfigured (クライアント JSON なし + 状態ファイル残存)
        self._write_state(residual_state)
        st_unconf = yt_api.get_youtube_live_status(
            client_secret_file=self.secret_path, state_file=self.state_path
        )
        self.assertEqual(st_unconf["state"], "unconfigured")
        self.assertFalse(st_unconf["active"])
        self.assertFalse(st_unconf["stream_prepared"])
        self.assertIsNone(st_unconf["reusable_stream"])
        self.assertIsNone(st_unconf["last_broadcast"])
        with self.assertRaises(yt_api.YouTubeLiveApiError) as cm_u1:
            yt_api.get_stream_credentials(
                client_secret_file=self.secret_path, state_file=self.state_path
            )
        self.assertEqual(cm_u1.exception.reason, "unconfigured")
        self.assertEqual(self._read_state_raw()["reusable_stream"]["stream_id"], "res-stream-1")

        # 2. unauthorized (クライアント JSON あり + refresh_token なし + 残存ストリーム/枠あり)
        self._write_secret(_make_web_client_secret())
        residual_no_tok = dict(residual_state)
        residual_no_tok["refresh_token"] = ""
        self._write_state(residual_no_tok)
        st_unauth = yt_api.get_youtube_live_status(
            client_secret_file=self.secret_path, state_file=self.state_path
        )
        self.assertEqual(st_unauth["state"], "unauthorized")
        self.assertFalse(st_unauth["active"])
        self.assertFalse(st_unauth["stream_prepared"])
        self.assertIsNone(st_unauth["reusable_stream"])
        self.assertIsNone(st_unauth["last_broadcast"])
        with self.assertRaises(yt_api.YouTubeLiveApiError) as cm_u2:
            yt_api.get_stream_credentials(
                client_secret_file=self.secret_path, state_file=self.state_path
            )
        self.assertEqual(cm_u2.exception.reason, "unauthorized")
        self.assertEqual(self._read_state_raw()["last_broadcast"]["broadcast_id"], "res-bc-1")

    def test_upstream_http_200_missing_access_token_maps_to_502(self):
        err = yt_api.classify_google_api_error(200, {"token_type": "Bearer"}, for_token_endpoint=True)
        self.assertEqual(err.status_code, 502)
        self.assertEqual(err.category, "other")

    def test_build_authorization_url_parameters(self):
        self._write_secret(_make_web_client_secret())
        url = yt_api.build_authorization_url("state-abc-123", client_secret_file=self.secret_path)
        parsed = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(parsed.query)
        self.assertEqual(parsed.scheme, "https")
        self.assertEqual(parsed.netloc, "accounts.google.com")
        self.assertEqual(parsed.path, "/o/oauth2/v2/auth")
        self.assertEqual(qs["client_id"], ["test-web-client-id"])
        self.assertEqual(qs["redirect_uri"], ["http://localhost:8080/api/youtube/callback"])
        self.assertEqual(qs["scope"], ["https://www.googleapis.com/auth/youtube.force-ssl"])
        self.assertEqual(qs["access_type"], ["offline"])
        self.assertEqual(qs["prompt"], ["consent"])
        self.assertEqual(qs["response_type"], ["code"])
        self.assertEqual(qs["state"], ["state-abc-123"])

    def test_production_default_constants_wiring_creates_0600_state(self):
        """T7: デフォルト引数・本番定数参照の経路を実際に踏む回帰テスト。"""
        self._write_secret(_make_web_client_secret())

        def fake_transport(url, method="GET", headers=None, body_bytes=None, timeout=10):
            if url == yt_api.GOOGLE_TOKEN_URL:
                return 200, json.dumps({
                    "access_token": "mem-only-access-tok",
                    "expires_in": 3600,
                    "refresh_token": "saved-refresh-tok",
                }).encode("utf-8")
            if url.startswith(f"{yt_api.YOUTUBE_API_BASE}/channels"):
                return 200, json.dumps({
                    "items": [{"id": "UC12345678901234567890", "snippet": {"title": "MyCh", "customUrl": "@mych"}}]
                }).encode("utf-8")
            raise AssertionError(f"unexpected url: {url}")

        transport = _RecordingTransport(fake_transport)
        with (
            mock.patch.object(yt_api, "YOUTUBE_CLIENT_SECRET_FILE", self.secret_path),
            mock.patch.object(yt_api, "YOUTUBE_API_STATE_FILE", self.state_path),
            mock.patch.object(yt_api, "_default_transport", side_effect=transport),
        ):
            status = yt_api.exchange_authorization_code("auth-code-1")

        self.assertEqual(status["state"], "authorized")
        self.assertTrue(status["active"])
        self.assertEqual(status["channel_id"], "UC12345678901234567890")
        self.assertEqual(status["channel_title"], "MyCh")
        # 秘密情報はステータスにもディスクの access_token にも出ない
        self.assertNotIn("mem-only-access-tok", json.dumps(status))
        self.assertNotIn("saved-refresh-tok", json.dumps(status))
        raw = self._read_state_raw()
        self.assertNotIn("access_token", raw)
        self.assertEqual(raw["refresh_token"], "saved-refresh-tok")
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(os.stat(self.state_path).st_mode), 0o600)

    def test_channel_match_check_variants_and_mismatch_preserves_existing_state(self):
        self._write_secret(_make_web_client_secret())
        existing_state = {
            "refresh_token": "existing-refresh",
            "channel_id": "UC_EXISTING_000000000000",
            "channel_title": "ExistingChannel",
            "reauth_required": False,
            "reusable_stream": {
                "stream_id": "stream-keep-1",
                "title": "keep",
                "rtmps_url": "rtmps://a.rtmp.youtube.com/live2",
                "stream_key": "keep-key",
            },
        }
        self._write_state(existing_state)

        def make_ch_transport(ch_id, custom_url):
            def _fn(url, method="GET", headers=None, body_bytes=None, timeout=10):
                if url == yt_api.GOOGLE_TOKEN_URL:
                    return 200, json.dumps({
                        "access_token": "acc-1",
                        "expires_in": 3600,
                        "refresh_token": "new-ref",
                    }).encode("utf-8")
                return 200, json.dumps({
                    "items": [{
                        "id": ch_id,
                        "snippet": {
                            "title": "ActualTitle",
                            **({"customUrl": custom_url} if custom_url is not None else {}),
                        },
                    }]
                }).encode("utf-8")
            return _RecordingTransport(_fn)

        # 1. UC... チャンネル ID 不一致 -> 403 拒否 & 既存状態保持
        with self.assertRaises(yt_api.YouTubeLiveApiError) as cm:
            yt_api.exchange_authorization_code(
                "code-1",
                client_secret_file=self.secret_path,
                state_file=self.state_path,
                configured_youtube_handle="UC_EXPECTED_0000000000",
                transport=make_ch_transport("UC_OTHER_1111111111111", "@other"),
            )
        self.assertEqual(cm.exception.status_code, 403)
        self.assertEqual(self._read_state_raw()["refresh_token"], "existing-refresh")
        self.assertEqual(self._read_state_raw()["reusable_stream"]["stream_id"], "stream-keep-1")

        # 2. ハンドル不一致 -> 403 拒否 & 既存状態保持
        with self.assertRaises(yt_api.YouTubeLiveApiError) as cm2:
            yt_api.exchange_authorization_code(
                "code-2",
                client_secret_file=self.secret_path,
                state_file=self.state_path,
                configured_youtube_handle="@expected_handle",
                transport=make_ch_transport("UC_OTHER_1111111111111", "@different_handle"),
            )
        self.assertEqual(cm2.exception.status_code, 403)
        self.assertEqual(self._read_state_raw()["channel_id"], "UC_EXISTING_000000000000")

        # 3. 同一チャンネル (UC_EXISTING_000000000000) の @handle 大文字小文字違い一致 -> reusable_stream 保持
        yt_api.exchange_authorization_code(
            "code-3",
            client_secret_file=self.secret_path,
            state_file=self.state_path,
            configured_youtube_handle="/@MyHandle",
            transport=make_ch_transport("UC_EXISTING_000000000000", "@myhandle"),
        )
        saved_same = self._read_state_raw()
        self.assertEqual(saved_same["reusable_stream"]["stream_id"], "stream-keep-1")

        # 4. customUrl 欠落時はフェイルオープンで許可、かつ別チャンネル切替時は旧 reusable_stream クリア
        yt_api.exchange_authorization_code(
            "code-4",
            client_secret_file=self.secret_path,
            state_file=self.state_path,
            configured_youtube_handle="@myhandle",
            transport=make_ch_transport("UC_NEW_222222222222222", None),
        )
        saved_diff = self._read_state_raw()
        self.assertEqual(saved_diff["channel_id"], "UC_NEW_222222222222222")
        self.assertIsNone(saved_diff["reusable_stream"])

        # 5. Google アカウントに YouTube チャンネルが無い場合 (items 空) は拒否・状態不変
        def empty_items_transport(url, method="GET", headers=None, body_bytes=None, timeout=10):
            if url == yt_api.GOOGLE_TOKEN_URL:
                return 200, json.dumps({"access_token": "acc-x", "expires_in": 3600, "refresh_token": "ref-x"}).encode("utf-8")
            return 200, json.dumps({"items": []}).encode("utf-8")

        with self.assertRaises(yt_api.YouTubeLiveApiError):
            yt_api.exchange_authorization_code(
                "code-5",
                client_secret_file=self.secret_path,
                state_file=self.state_path,
                configured_youtube_handle="@your_channel",
                transport=_RecordingTransport(empty_items_transport),
            )
        self.assertEqual(self._read_state_raw()["channel_id"], "UC_NEW_222222222222222")

    def test_token_cache_refresh_and_401_retry_and_permanent_failure(self):
        self._write_secret(_make_web_client_secret())
        self._write_state({
            "refresh_token": "ref-1",
            "channel_id": "UC111",
            "channel_title": "Ch1",
            "reauth_required": False,
            "reusable_stream": {
                "stream_id": "str-1",
                "title": "OBS_Widgets Reusable Stream",
                "rtmps_url": "rtmps://a.rtmp.youtube.com/live2",
                "stream_key": "sec-key-1",
            },
            "last_broadcast": {
                "broadcast_id": "bc-old",
                "title": "old",
            },
        })

        now_box = [1_700_000_000.0]
        token_counter = [0]

        def clock():
            return now_box[0]

        def handler_fn(url, method, headers, body_bytes, call_idx):
            if url == yt_api.GOOGLE_TOKEN_URL:
                token_counter[0] += 1
                return 200, json.dumps({
                    "access_token": f"acc-{token_counter[0]}",
                    "expires_in": 3600,
                }).encode("utf-8")
            if "liveBroadcasts?" in url:
                # 1回目は 401 を返し、リフレッシュ後 2回目で成功させる
                if headers.get("Authorization") == "Bearer acc-1":
                    return 401, json.dumps({"error": {"code": 401, "message": "expired"}}).encode("utf-8")
                return 200, json.dumps({"id": "bc-1", "status": {"lifeCycleStatus": "ready"}}).encode("utf-8")
            if "liveBroadcasts/bind" in url:
                return 200, json.dumps({
                    "id": "bc-1",
                    "snippet": {"title": "テスト配信", "description": "概要"},
                    "status": {"privacyStatus": "public", "lifeCycleStatus": "ready"},
                }).encode("utf-8")
            raise AssertionError(f"unexpected {url}")

        transport = _RecordingTransport(handler_fn)
        # 1. 初回リフレッシュで acc-1 をキャッシュ
        t1 = yt_api.refresh_access_token(
            client_secret_file=self.secret_path, state_file=self.state_path, transport=transport, time_fn=clock
        )
        self.assertEqual(t1, "acc-1")
        # 2. 有効期限マージン内なら再取得せずキャッシュ利用
        now_box[0] += 3500.0
        t2 = yt_api.refresh_access_token(
            client_secret_file=self.secret_path, state_file=self.state_path, transport=transport, time_fn=clock
        )
        self.assertEqual(t2, "acc-1")
        self.assertEqual(token_counter[0], 1)

        # 3. API 呼び出しが 401 を返すと 1 回リフレッシュ (acc-2) してリトライ成功
        bc = yt_api.create_and_bind_broadcast(
            "テスト配信",
            "概要",
            client_secret_file=self.secret_path,
            state_file=self.state_path,
            transport=transport,
            time_fn=clock,
        )
        self.assertEqual(bc["broadcast_id"], "bc-1")
        self.assertEqual(token_counter[0], 2)

        # 4. invalid_grant で恒久失敗した時は reauth_required=True かつ永続ストリーム＆直近枠を保持
        def revoked_transport(url, method, headers, body_bytes, call_idx):
            return 400, json.dumps({"error": "invalid_grant", "error_description": "Token expired"}).encode("utf-8")

        yt_api._clear_token_cache()
        with self.assertRaises(yt_api.YouTubeLiveApiError) as cm:
            yt_api.refresh_access_token(
                client_secret_file=self.secret_path,
                state_file=self.state_path,
                transport=_RecordingTransport(revoked_transport),
                time_fn=clock,
            )
        self.assertEqual(cm.exception.category, "auth_expired")
        st = yt_api.get_youtube_live_status(client_secret_file=self.secret_path, state_file=self.state_path)
        self.assertEqual(st["state"], "reauth_required")
        self.assertFalse(st["active"])
        self.assertTrue(st["stream_prepared"])
        self.assertEqual(st["last_broadcast"]["broadcast_id"], "bc-1")

    def test_reusable_stream_created_once_and_broadcast_payload(self):
        self._write_secret(_make_web_client_secret())
        self._write_state({
            "refresh_token": "ref-1",
            "channel_id": "UC111",
            "reauth_required": False,
        })
        now_box = [1_700_000_000.0]

        def handler_fn(url, method, headers, body_bytes, call_idx):
            if url == yt_api.GOOGLE_TOKEN_URL:
                return 200, json.dumps({"access_token": "acc-ok", "expires_in": 3600}).encode("utf-8")
            if "liveStreams?" in url:
                body = json.loads(body_bytes.decode("utf-8"))
                self.assertEqual(body["cdn"]["ingestionType"], "rtmp")
                self.assertEqual(body["cdn"]["resolution"], "variable")
                self.assertEqual(body["cdn"]["frameRate"], "variable")
                self.assertTrue(body["contentDetails"]["isReusable"])
                return 200, json.dumps({
                    "id": "stream-created-1",
                    "snippet": {"title": body["snippet"]["title"]},
                    "cdn": {
                        "ingestionType": "rtmp",
                        "resolution": "variable",
                        "frameRate": "variable",
                        "ingestionInfo": {
                            "rtmpsIngestionAddress": "rtmps://a.rtmp.youtube.com/live2",
                            "streamName": "secret-stream-key-xyz",
                        },
                    },
                }).encode("utf-8")
            if "liveBroadcasts?" in url:
                body = json.loads(body_bytes.decode("utf-8"))
                self.assertEqual(body["snippet"]["title"], "今日の配信")
                self.assertEqual(body["snippet"]["description"], "説明文")
                self.assertEqual(body["snippet"]["scheduledStartTime"], "2023-11-14T22:13:50Z")
                self.assertTrue(body["contentDetails"]["enableAutoStart"])
                self.assertTrue(body["contentDetails"]["enableAutoStop"])
                self.assertFalse(body["status"]["selfDeclaredMadeForKids"])
                self.assertEqual(body["status"]["privacyStatus"], "public")
                return 200, json.dumps({
                    "id": "bc-created-1",
                    "status": {"lifeCycleStatus": "ready", "privacyStatus": "public"},
                }).encode("utf-8")
            if "liveBroadcasts/bind?" in url:
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
                self.assertEqual(qs["id"], ["bc-created-1"])
                self.assertEqual(qs["streamId"], ["stream-created-1"])
                self.assertEqual(qs["part"], ["id,snippet,contentDetails,status"])
                return 200, json.dumps({
                    "id": "bc-created-1",
                    "snippet": {"title": "今日の配信", "description": "説明文"},
                    "status": {"lifeCycleStatus": "ready", "privacyStatus": "public"},
                }).encode("utf-8")
            raise AssertionError(f"unexpected {url}")

        transport = _RecordingTransport(handler_fn)
        s1 = yt_api.ensure_reusable_stream(
            client_secret_file=self.secret_path,
            state_file=self.state_path,
            transport=transport,
            time_fn=lambda: now_box[0],
        )
        self.assertEqual(s1["stream_id"], "stream-created-1")
        self.assertNotIn("rtmps_url", s1)
        self.assertNotIn("stream_key", s1)
        calls_after_first = len(transport.calls)

        # 2回目は既存流用で API を呼ばない
        s2 = yt_api.ensure_reusable_stream(
            client_secret_file=self.secret_path,
            state_file=self.state_path,
            transport=transport,
            time_fn=lambda: now_box[0],
        )
        self.assertEqual(s2["stream_id"], "stream-created-1")
        self.assertEqual(len(transport.calls), calls_after_first)

        # ストリーム資格情報取得ヘルパーのみが RTMPS URL とキーを返す
        creds = yt_api.get_stream_credentials(
            client_secret_file=self.secret_path, state_file=self.state_path
        )
        self.assertEqual(creds["rtmps_url"], "rtmps://a.rtmp.youtube.com/live2")
        self.assertEqual(creds["stream_key"], "secret-stream-key-xyz")

        # 枠作成 & 紐づけ
        bc = yt_api.create_and_bind_broadcast(
            "  今日の配信  ",
            "説明文",
            client_secret_file=self.secret_path,
            state_file=self.state_path,
            transport=transport,
            time_fn=lambda: now_box[0],
        )
        self.assertEqual(bc["watch_url"], "https://www.youtube.com/watch?v=bc-created-1")
        self.assertEqual(bc["privacy_status"], "public")
        # liveStreams.insert は再実行されていない
        stream_insert_calls = [c for c in transport.calls if "liveStreams?" in c["url"]]
        self.assertEqual(len(stream_insert_calls), 1)

    def test_broadcast_input_validation_t3_rejects_without_api_calls(self):
        self._write_secret(_make_web_client_secret())
        self._write_state({"refresh_token": "ref-1", "channel_id": "UC1", "reauth_required": False})
        transport = _RecordingTransport(lambda *args: (200, b"{}"))

        bad_cases = [
            ("", "", "public", False),
            ("   ", "", "public", False),
            (123, "", "public", False),
            ("a" * 101, "", "public", False),
            ("bad <title>", "", "public", False),
            ("bad >title", "", "public", False),
            ("ok", 123, "public", False),
            ("ok", "あ" * 1667, "public", False),  # 5001 UTF-8 bytes
            ("ok", "", "", True),
            ("ok", "", "friends_only", True),
            ("ok", "", None, True),
        ]
        for title, desc, privacy, priv_present in bad_cases:
            with self.assertRaises(yt_api.YouTubeLiveApiError) as cm:
                yt_api.create_and_bind_broadcast(
                    title,
                    desc,
                    privacy,
                    privacy_key_present=priv_present,
                    client_secret_file=self.secret_path,
                    state_file=self.state_path,
                    transport=transport,
                )
            self.assertEqual(cm.exception.category, "invalid_input")
            self.assertEqual(cm.exception.status_code, 400)
        self.assertEqual(transport.calls, [])

    def test_error_classification_t6_and_transient_preserves_auth(self):
        self._write_secret(_make_web_client_secret())
        self._write_state({
            "refresh_token": "ref-1",
            "channel_id": "UC1",
            "reauth_required": False,
            "reusable_stream": {
                "stream_id": "str-1",
                "rtmps_url": "rtmps://a.rtmp.youtube.com/live2",
                "stream_key": "k",
            },
        })
        yt_api._set_token_cache("acc-ok", 3600, self.state_path, "UC1", 1_700_000_000.0)

        cases = [
            (403, {"error": {"errors": [{"reason": "quotaExceeded"}], "message": "quota"}}, "quota_exceeded"),
            (429, {"error": {"message": "rate"}}, "quota_exceeded"),
            (400, {"error": {"errors": [{"reason": "invalidTitle"}], "message": "bad title"}}, "invalid_input"),
            (403, {"error": {"errors": [{"reason": "liveStreamingNotEnabled"}], "message": "not enabled"}}, "other"),
            (503, {"error": {"message": "backend down"}}, "other"),
        ]
        for code, payload, expected_cat in cases:
            transport = _RecordingTransport(
                lambda url, method, headers, body, idx, c=code, p=payload: (c, json.dumps(p).encode("utf-8"))
            )
            with self.assertRaises(yt_api.YouTubeLiveApiError) as cm:
                yt_api.create_and_bind_broadcast(
                    "配信",
                    client_secret_file=self.secret_path,
                    state_file=self.state_path,
                    transport=transport,
                    time_fn=lambda: 1_700_000_000.0,
                )
            self.assertEqual(cm.exception.category, expected_cat)
            st = yt_api.get_youtube_live_status(
                client_secret_file=self.secret_path, state_file=self.state_path
            )
            self.assertEqual(st["state"], "authorized")
            self.assertTrue(st["stream_prepared"])


class TestYouTubeLiveApiHttp(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.secret_path = os.path.join(self.tmpdir.name, "youtube_api_client_secret.json")
        self.state_path = os.path.join(self.tmpdir.name, "youtube_api_state.json")
        self.twitch_cfg_path = os.path.join(self.tmpdir.name, "twitch_config.json")
        with open(self.twitch_cfg_path, "w", encoding="utf-8") as f:
            json.dump({
                "api_token": "secret-widget-token",
                "youtube_handle": "@your_channel",
            }, f)

        self.patch_cfg = mock.patch.object(server_config, "CONFIG_FILE", self.twitch_cfg_path)
        self.patch_sec = mock.patch.object(yt_api, "YOUTUBE_CLIENT_SECRET_FILE", self.secret_path)
        self.patch_sta = mock.patch.object(yt_api, "YOUTUBE_API_STATE_FILE", self.state_path)
        self.patch_cfg.start()
        self.patch_sec.start()
        self.patch_sta.start()
        server_config._CONFIG_CACHE["key"] = None
        server_config._CONFIG_CACHE["value"] = None
        yt_api._clear_token_cache()

        with server_handler._oauth_state_lock:
            server_handler._pending_oauth_states.clear()
        with server_handler._youtube_oauth_state_lock:
            server_handler._pending_youtube_oauth_states.clear()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), server_handler.UnifiedWidgetHandler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.patch_sta.stop()
        self.patch_sec.stop()
        self.patch_cfg.stop()
        server_config._CONFIG_CACHE["key"] = None
        server_config._CONFIG_CACHE["value"] = None
        yt_api._clear_token_cache()
        with server_handler._oauth_state_lock:
            server_handler._pending_oauth_states.clear()
        with server_handler._youtube_oauth_state_lock:
            server_handler._pending_youtube_oauth_states.clear()
        self.tmpdir.cleanup()

    def test_oauth_flow_isolation_and_error_callback(self):
        # 1. 未設定時は 400 HTML（未使用の state も発行しない）
        st, _, body = _raw_http_request(self.port, "GET", "/api/youtube/auth")
        self.assertEqual(st, 400)
        self.assertIn("youtube_api_client_secret.json", body.decode("utf-8"))
        with server_handler._youtube_oauth_state_lock:
            self.assertEqual(len(server_handler._pending_youtube_oauth_states), 0)

        # 2. 非ローカルは 403
        with open(self.secret_path, "w", encoding="utf-8") as f:
            json.dump(_make_web_client_secret(), f)
        with mock.patch.object(
            server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False
        ):
            st, _, _ = _raw_http_request(self.port, "GET", "/api/youtube/auth")
            self.assertEqual(st, 403)

        # 3. auth 開始 -> 302、独立ストアのみ増え Twitch ストアは汚染されない
        st, hdrs, _ = _raw_http_request(self.port, "GET", "/api/youtube/auth")
        self.assertEqual(st, 302)
        loc = hdrs["location"]
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(loc).query)
        yt_state = qs["state"][0]
        with server_handler._oauth_state_lock:
            self.assertEqual(len(server_handler._pending_oauth_states), 0)

        # 4. Twitch state を YouTube コールバックに渡しても拒否される
        tw_state = server_handler._issue_oauth_state()
        st_bad, _, _ = _raw_http_request(
            self.port, "GET", f"/api/youtube/callback?code=c1&state={tw_state}"
        )
        self.assertEqual(st_bad, 400)

        # 5. Google ?error=... 応答で state が消費され HTML エスケープされる
        st_err, _, body_err = _raw_http_request(
            self.port,
            "GET",
            f"/api/youtube/callback?error=%3Cscript%3Ealert(1)%3C/script%3E&state={yt_state}",
        )
        self.assertEqual(st_err, 400)
        err_text = body_err.decode("utf-8")
        self.assertNotIn("<script>alert(1)</script>", err_text)
        self.assertIn("&lt;script&gt;", err_text)
        # 同じ state の再利用は拒否
        st_replay, _, _ = _raw_http_request(
            self.port, "GET", f"/api/youtube/callback?code=c1&state={yt_state}"
        )
        self.assertEqual(st_replay, 400)

        # 6. 正常コールバック
        st2, hdrs2, _ = _raw_http_request(self.port, "GET", "/api/youtube/auth")
        self.assertEqual(st2, 302)
        yt_state2 = urllib.parse.parse_qs(urllib.parse.urlparse(hdrs2["location"]).query)["state"][0]

        def ok_transport(url, method="GET", headers=None, body_bytes=None, timeout=10):
            if url == yt_api.GOOGLE_TOKEN_URL:
                return 200, json.dumps({
                    "access_token": "acc-cb",
                    "expires_in": 3600,
                    "refresh_token": "ref-cb",
                }).encode("utf-8")
            return 200, json.dumps({
                "items": [{"id": "UC_CB_123456789012345", "snippet": {"title": "CbCh", "customUrl": "@cb"}}]
            }).encode("utf-8")

        with mock.patch.object(yt_api, "_default_transport", side_effect=ok_transport):
            st_ok, _, body_ok = _raw_http_request(
                self.port, "GET", f"/api/youtube/callback?code=code-ok&state={yt_state2}"
            )
        self.assertEqual(st_ok, 200)
        html_ok = body_ok.decode("utf-8")
        self.assertIn("obs_widgets_youtube_auth_v1", html_ok)
        self.assertIn("CbCh", html_ok)

    def test_cross_origin_and_auth_guards_and_secret_non_exposure(self):
        with open(self.secret_path, "w", encoding="utf-8") as f:
            json.dump(_make_web_client_secret(), f)
        with open(self.state_path, "w", encoding="utf-8") as f:
            json.dump({
                "refresh_token": "super-secret-refresh-token",
                "channel_id": "UC12345678901234567890",
                "channel_title": "TestChannel",
                "reauth_required": False,
                "reusable_stream": {
                    "stream_id": "stream-id-1",
                    "title": "OBS_Widgets Reusable Stream",
                    "rtmps_url": "rtmps://a.rtmp.youtube.com/live2",
                    "stream_key": "super-secret-stream-key",
                },
            }, f)

        # 1. Origin: null はすべて 403
        st, _, _ = _raw_http_request(
            self.port, "GET", "/api/youtube/live/status", headers={"Origin": "null"}
        )
        self.assertEqual(st, 403)
        for ep in (
            "/api/youtube/live/stream",
            "/api/youtube/live/stream-credentials",
            "/api/youtube/live/broadcast",
        ):
            st, _, _ = _raw_http_request(
                self.port,
                "POST",
                ep,
                body=b"{}",
                headers={"Content-Type": "application/json", "Origin": "null"},
            )
            self.assertEqual(st, 403)

        # 2. CORS 許可先 (sayonari.github.io) でもトークン無しなら越境読み取り・操作は 403
        st, _, _ = _raw_http_request(
            self.port,
            "GET",
            "/api/youtube/live/status",
            headers={"Origin": "https://sayonari.github.io"},
        )
        self.assertEqual(st, 403)
        for ep in (
            "/api/youtube/live/stream",
            "/api/youtube/live/stream-credentials",
            "/api/youtube/live/broadcast",
        ):
            st, _, _ = _raw_http_request(
                self.port,
                "POST",
                ep,
                body=b"{}",
                headers={
                    "Content-Type": "application/json",
                    "Origin": "https://sayonari.github.io",
                },
            )
            self.assertEqual(st, 403)

        # 3. 非ローカルかつトークン無しは 401
        with mock.patch.object(
            server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False
        ):
            st, _, _ = _raw_http_request(self.port, "GET", "/api/youtube/live/status")
            self.assertEqual(st, 401)
            st_c, _, _ = _raw_http_request(
                self.port,
                "POST",
                "/api/youtube/live/stream-credentials",
                body=b"{}",
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(st_c, 401)

        # 4. 通常の /api/youtube/live/status, /api/config, /api/status には秘密情報が出ない
        same_origin_headers = {
            "Origin": f"http://127.0.0.1:{self.port}",
            "Content-Type": "application/json",
        }
        st_live, _, body_live = _raw_http_request(
            self.port, "GET", "/api/youtube/live/status"
        )
        self.assertEqual(st_live, 200)
        live_text = body_live.decode("utf-8")
        for secret_val in (
            "test-web-client-secret",
            "super-secret-refresh-token",
            "super-secret-stream-key",
            "rtmps://a.rtmp.youtube.com/live2",
        ):
            self.assertNotIn(secret_val, live_text)

        _, _, body_cfg = _raw_http_request(self.port, "GET", "/api/config")
        for secret_val in (
            "test-web-client-secret",
            "super-secret-refresh-token",
            "super-secret-stream-key",
        ):
            self.assertNotIn(secret_val, body_cfg.decode("utf-8"))

        # 5. POST /api/youtube/live/stream-credentials (同一オリジン) で RTMPS URL & キー取得
        st_creds, _, body_creds = _raw_http_request(
            self.port,
            "POST",
            "/api/youtube/live/stream-credentials",
            body=b"{}",
            headers=same_origin_headers,
        )
        self.assertEqual(st_creds, 200)
        creds_json = json.loads(body_creds.decode("utf-8"))
        self.assertEqual(creds_json["rtmps_url"], "rtmps://a.rtmp.youtube.com/live2")
        self.assertEqual(creds_json["stream_key"], "super-secret-stream-key")

        # 6. モジュール無効化時は 404
        with mock.patch.object(server_handler, "_YOUTUBE_LIVE_API_ENABLED", False):
            st_404, _, _ = _raw_http_request(self.port, "GET", "/api/youtube/live/status")
            self.assertEqual(st_404, 404)
            st_p404, _, _ = _raw_http_request(
                self.port,
                "POST",
                "/api/youtube/live/broadcast",
                body=json.dumps({"title": "test"}).encode("utf-8"),
                headers=same_origin_headers,
            )
            self.assertEqual(st_p404, 404)

    def test_http_stream_broadcast_error_classification_callback_and_token_paths(self):
        with open(self.secret_path, "w", encoding="utf-8") as f:
            json.dump(_make_web_client_secret(), f)
        with open(self.state_path, "w", encoding="utf-8") as f:
            json.dump({
                "refresh_token": "valid-refresh-tok",
                "channel_id": "UC_HTTP_1",
                "channel_title": "HttpChannel",
                "reauth_required": False,
            }, f)

        same_origin_headers = {
            "Origin": f"http://127.0.0.1:{self.port}",
            "Content-Type": "application/json",
        }

        # 1. POST /api/youtube/live/stream: 非文字列 title は 400 invalid_input
        st_bad_stream, _, body_bad_stream = _raw_http_request(
            self.port,
            "POST",
            "/api/youtube/live/stream",
            body=json.dumps({"title": 12345}).encode("utf-8"),
            headers=same_origin_headers,
        )
        self.assertEqual(st_bad_stream, 400)
        err_stream_json = json.loads(body_bad_stream.decode("utf-8"))
        self.assertEqual(err_stream_json["error_category"], "invalid_input")

        # 2. POST /api/youtube/live/stream 正常系 (200、rtmps_url / stream_key 非露出)
        def stream_and_bc_transport(url, method="GET", headers=None, body_bytes=None, timeout=10):
            if url == yt_api.GOOGLE_TOKEN_URL:
                return 200, json.dumps({"access_token": "acc-http-1", "expires_in": 3600}).encode("utf-8")
            if "liveStreams?" in url:
                return 200, json.dumps({
                    "id": "str-http-1",
                    "snippet": {"title": "OBS_Widgets Reusable Stream"},
                    "cdn": {
                        "ingestionType": "rtmp",
                        "resolution": "variable",
                        "frameRate": "variable",
                        "ingestionInfo": {
                            "rtmpsIngestionAddress": "rtmps://a.rtmp.youtube.com/live2",
                            "streamName": "secret-http-stream-key",
                        },
                    },
                }).encode("utf-8")
            if "liveBroadcasts?" in url:
                return 200, json.dumps({
                    "id": "bc-http-1",
                    "status": {"lifeCycleStatus": "ready", "privacyStatus": "unlisted"},
                }).encode("utf-8")
            if "liveBroadcasts/bind?" in url:
                return 200, json.dumps({
                    "id": "bc-http-1",
                    "snippet": {"title": "HTTP 配信", "description": "HTTP テスト"},
                    "status": {"lifeCycleStatus": "ready", "privacyStatus": "unlisted"},
                }).encode("utf-8")
            raise AssertionError(f"unexpected {url}")

        with mock.patch.object(yt_api, "_default_transport", side_effect=stream_and_bc_transport):
            st_s, _, body_s = _raw_http_request(
                self.port,
                "POST",
                "/api/youtube/live/stream",
                body=b"{}",
                headers=same_origin_headers,
            )
            self.assertEqual(st_s, 200)
            s_text = body_s.decode("utf-8")
            self.assertNotIn("secret-http-stream-key", s_text)
            self.assertNotIn("rtmps_url", s_text)
            s_json = json.loads(s_text)
            self.assertEqual(s_json["reusable_stream"]["stream_id"], "str-http-1")

            # 3. POST /api/youtube/live/broadcast 正常系 (privacyStatus キー使用)
            st_b, _, body_b = _raw_http_request(
                self.port,
                "POST",
                "/api/youtube/live/broadcast",
                body=json.dumps({
                    "title": "HTTP 配信",
                    "description": "HTTP テスト",
                    "privacyStatus": "unlisted",
                }).encode("utf-8"),
                headers=same_origin_headers,
            )
            self.assertEqual(st_b, 200)
            b_json = json.loads(body_b.decode("utf-8"))
            self.assertEqual(b_json["broadcast"]["broadcast_id"], "bc-http-1")
            self.assertEqual(b_json["broadcast"]["privacy_status"], "unlisted")
            self.assertEqual(b_json["live_status"]["last_broadcast"]["broadcast_id"], "bc-http-1")

        # 4. 非ローカル (_client_is_local=False) + 有効 X-Widget-Token で status / stream-credentials 許可
        with mock.patch.object(
            server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False
        ):
            token_headers = {
                "X-Widget-Token": "secret-widget-token",
                "Origin": "https://sayonari.github.io",
                "Content-Type": "application/json",
            }
            st_tok_status, _, _ = _raw_http_request(
                self.port, "GET", "/api/youtube/live/status", headers=token_headers
            )
            self.assertEqual(st_tok_status, 200)
            st_tok_creds, _, body_tok_creds = _raw_http_request(
                self.port,
                "POST",
                "/api/youtube/live/stream-credentials",
                body=b"{}",
                headers=token_headers,
            )
            self.assertEqual(st_tok_creds, 200)
            self.assertEqual(
                json.loads(body_tok_creds.decode("utf-8"))["stream_key"],
                "secret-http-stream-key",
            )

        # 5. _send_youtube_live_api_error() 経由の分類済みエラー JSON 確認
        err_cases = (
            (
                429,
                {"error": {"errors": [{"reason": "quotaExceeded"}], "message": "quota"}},
                429,
                "quota_exceeded",
                "クォータ超過",
            ),
            (
                400,
                {"error": {"errors": [{"reason": "invalidTitle"}], "message": "bad"}},
                400,
                "invalid_input",
                "入力不正",
            ),
            (
                500,
                {"error": {"message": "server err"}},
                502,
                "other",
                "その他",
            ),
        )
        for up_code, up_payload, exp_http, exp_cat, exp_label in err_cases:
            with mock.patch.object(
                yt_api,
                "_default_transport",
                side_effect=lambda *a, c=up_code, p=up_payload, **kw: (c, json.dumps(p).encode("utf-8")),
            ):
                st_err, _, body_err = _raw_http_request(
                    self.port,
                    "POST",
                    "/api/youtube/live/broadcast",
                    body=json.dumps({"title": "エラー確認"}).encode("utf-8"),
                    headers=same_origin_headers,
                )
            self.assertEqual(st_err, exp_http)
            err_json = json.loads(body_err.decode("utf-8"))
            self.assertEqual(err_json["error_category"], exp_cat)
            self.assertEqual(err_json["error_label"], exp_label)
            self.assertIn("reason", err_json)

        # 5b. トークン失効 (invalid_grant) -> 401 auth_expired、かつ上流 200 access_token 欠落 -> 502
        yt_api._clear_token_cache()
        with mock.patch.object(
            yt_api,
            "_default_transport",
            side_effect=lambda *a, **kw: (200, json.dumps({"token_type": "Bearer"}).encode("utf-8")),
        ):
            st_200_bad, _, body_200_bad = _raw_http_request(
                self.port,
                "POST",
                "/api/youtube/live/broadcast",
                body=json.dumps({"title": "異常200確認"}).encode("utf-8"),
                headers=same_origin_headers,
            )
        self.assertEqual(st_200_bad, 502)
        self.assertEqual(json.loads(body_200_bad.decode("utf-8"))["error_category"], "other")

        yt_api._clear_token_cache()
        with mock.patch.object(
            yt_api,
            "_default_transport",
            side_effect=lambda *a, **kw: (400, json.dumps({"error": "invalid_grant"}).encode("utf-8")),
        ):
            st_auth_err, _, body_auth_err = _raw_http_request(
                self.port,
                "POST",
                "/api/youtube/live/broadcast",
                body=json.dumps({"title": "失効確認"}).encode("utf-8"),
                headers=same_origin_headers,
            )
        self.assertEqual(st_auth_err, 401)
        self.assertEqual(json.loads(body_auth_err.decode("utf-8"))["error_category"], "auth_expired")

        # 6. callback: 非ローカル 403、チャンネル不一致 403、交換例外 502 + ログの code/state マスク
        with open(self.twitch_cfg_path, "w", encoding="utf-8") as f:
            json.dump({
                "api_token": "secret-widget-token",
                "youtube_handle": "UC_EXPECTED_CHANNEL_00",
            }, f)
        server_config._CONFIG_CACHE["key"] = None
        server_config._CONFIG_CACHE["value"] = None

        with mock.patch.object(
            server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False
        ):
            st_cb_nonlocal, _, _ = _raw_http_request(
                self.port, "GET", "/api/youtube/callback?code=c&state=s"
            )
            self.assertEqual(st_cb_nonlocal, 403)

        st_auth, hdrs_auth, _ = _raw_http_request(self.port, "GET", "/api/youtube/auth")
        self.assertEqual(st_auth, 302)
        cb_state_1 = urllib.parse.parse_qs(urllib.parse.urlparse(hdrs_auth["location"]).query)["state"][0]

        def mismatch_transport(url, method="GET", headers=None, body_bytes=None, timeout=10):
            if url == yt_api.GOOGLE_TOKEN_URL:
                return 200, json.dumps({
                    "access_token": "acc-mm",
                    "expires_in": 3600,
                    "refresh_token": "ref-mm",
                }).encode("utf-8")
            return 200, json.dumps({
                "items": [{"id": "UC_OTHER_CHANNEL_999", "snippet": {"title": "WrongCh"}}]
            }).encode("utf-8")

        stderr_buf = io.StringIO()
        with (
            mock.patch.object(yt_api, "_default_transport", side_effect=mismatch_transport),
            mock.patch("sys.stderr", stderr_buf),
        ):
            st_mm, _, body_mm = _raw_http_request(
                self.port,
                "GET",
                f"/api/youtube/callback?code=SENSITIVE_AUTH_CODE_XYZ&state={cb_state_1}",
            )
        self.assertEqual(st_mm, 403)
        self.assertIn("一致しません", body_mm.decode("utf-8"))
        log_output = stderr_buf.getvalue()
        self.assertIn("/api/youtube/callback?<redacted>", log_output)
        self.assertNotIn("SENSITIVE_AUTH_CODE_XYZ", log_output)
        self.assertNotIn(cb_state_1, log_output)

        # トークン交換失敗時の HTML エラー応答と既存状態保持
        st_auth2, hdrs_auth2, _ = _raw_http_request(self.port, "GET", "/api/youtube/auth")
        self.assertEqual(st_auth2, 302)
        cb_state_2 = urllib.parse.parse_qs(urllib.parse.urlparse(hdrs_auth2["location"]).query)["state"][0]
        with mock.patch.object(
            yt_api, "_default_transport", side_effect=RuntimeError("boom")
        ):
            st_ex, _, body_ex = _raw_http_request(
                self.port, "GET", f"/api/youtube/callback?code=c-fail&state={cb_state_2}"
            )
        self.assertEqual(st_ex, 502)
        self.assertIn("認可を完了できませんでした", body_ex.decode("utf-8"))
        with open(self.state_path, "r", encoding="utf-8") as f:
            self.assertEqual(json.load(f)["channel_id"], "UC_HTTP_1")


if __name__ == "__main__":
    unittest.main(verbosity=2)

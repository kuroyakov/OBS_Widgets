#!/usr/bin/env python3
"""
ツイキャス（TwitCasting）コメント対応の単体・統合テスト (Issue #131)

対象:
- server/twitcasting_chat.py (OAuth ヘルパー、TwitCastingChatManager 状態遷移・ポーリング・エラー分類・世代管理・重複排除・テスト発火)
- server/handler.py (/api/twitcasting/auth, /callback, /poll, /reconnect, /test, /api/config 秘密非露出, /api/twitch/save-config 検証, モジュール不在時 404)
- server/config.py (保護キー・プレースホルダ除去)
- server/feed_log.py (kind="movie" 枠境界記録・セッション非干渉・platform/movie_id タグ保持)
- CommentViewer フロントエンド (アバターフォールバックで Twitch API を呼ばないこと・FeedLog への platform/movie_id 付与)
"""

from collections import OrderedDict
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
import urllib.parse
from http.server import ThreadingHTTPServer
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from server import config as server_config  # noqa: E402
from server import feed_log as server_feed_log  # noqa: E402
from server import handler as server_handler  # noqa: E402
from server import twitcasting_chat as tc_mod  # noqa: E402


def _read_feed_entries(log_dir):
    if not os.path.isdir(log_dir):
        return []
    entries = []
    for name in sorted(os.listdir(log_dir)):
        if name.startswith("feed-") and name.endswith(".jsonl"):
            with open(os.path.join(log_dir, name), "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line:
                        entries.append(json.loads(line))
    return entries


class _IsolatedEnvMixin:
    def _setup_env(self):
        self._tmpdir = tempfile.mkdtemp(prefix="obs_widgets_tc_test_")
        self.config_file = os.path.join(self._tmpdir, "twitch_config.json")
        self.log_dir = os.path.join(self._tmpdir, "logs")

        self._orig_config_file = server_config.CONFIG_FILE
        self._orig_config_cache = dict(server_config._CONFIG_CACHE)
        server_config.CONFIG_FILE = self.config_file
        server_config._CONFIG_CACHE["key"] = None
        server_config._CONFIG_CACHE["value"] = None

        self._orig_log_dir = server_feed_log.LOG_DIR
        self._orig_session_open = server_feed_log._session_open
        self._orig_seen_ids = set(server_feed_log._seen_ids)
        self._orig_off_seen = OrderedDict(server_feed_log._off_stream_seen_ids)
        self._orig_state_restored = server_feed_log._state_restored

        with server_feed_log._lock:
            server_feed_log.LOG_DIR = self.log_dir
            server_feed_log._session_open = False
            server_feed_log._seen_ids = set()
            server_feed_log._off_stream_seen_ids = OrderedDict()
            server_feed_log._state_restored = True

        with server_handler._twitcasting_oauth_state_lock:
            server_handler._pending_twitcasting_oauth_states.clear()

    def _teardown_env(self):
        with server_feed_log._lock:
            server_feed_log.LOG_DIR = self._orig_log_dir
            server_feed_log._session_open = self._orig_session_open
            server_feed_log._seen_ids = self._orig_seen_ids
            server_feed_log._off_stream_seen_ids = self._orig_off_seen
            server_feed_log._state_restored = self._orig_state_restored

        server_config.CONFIG_FILE = self._orig_config_file
        server_config._CONFIG_CACHE["key"] = self._orig_config_cache["key"]
        server_config._CONFIG_CACHE["value"] = self._orig_config_cache["value"]

        with server_handler._twitcasting_oauth_state_lock:
            server_handler._pending_twitcasting_oauth_states.clear()

        shutil.rmtree(self._tmpdir, ignore_errors=True)

    def _write_config(self, obj):
        with open(self.config_file, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False)
        st = os.stat(self.config_file)
        os.utime(self.config_file, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))


class TestTwitCastingConfigAndValidation(_IsolatedEnvMixin, unittest.TestCase):
    def setUp(self):
        self._setup_env()

    def tearDown(self):
        self._teardown_env()

    def test_validate_twitcasting_user_id(self):
        self.assertEqual(tc_mod.validate_twitcasting_user_id(""), "")
        self.assertEqual(tc_mod.validate_twitcasting_user_id("  "), "")
        self.assertEqual(tc_mod.validate_twitcasting_user_id("c:my_screen_id"), "c:my_screen_id")
        self.assertEqual(tc_mod.validate_twitcasting_user_id("twitcasting_jp"), "twitcasting_jp")

        for bad in ("user name", "a/b", "a?b", "a#b", "../etc", "a\\b", "abc\x00def", 123, "x" * 129):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    tc_mod.validate_twitcasting_user_id(bad)

    def test_protected_keys_and_placeholder_scrubbing(self):
        self._write_config({
            "twitcasting_client_id": "YOUR_TC_CLIENT_ID",
            "twitcasting_client_secret": "YOUR_TC_CLIENT_SECRET",
            "twitcasting_access_token": "YOUR_TC_TOKEN",
        })
        cfg = server_config.load_twitch_config()
        self.assertEqual(cfg["twitcasting_client_id"], "")
        self.assertEqual(cfg["twitcasting_client_secret"], "")
        self.assertEqual(cfg["twitcasting_access_token"], "")

        # 実値保存後に空文字で上書きされないこと (T2)
        server_config.save_twitch_config({
            "twitcasting_client_id": "real_cid",
            "twitcasting_client_secret": "real_secret",
            "twitcasting_access_token": "real_token",
        })
        server_config.save_twitch_config({
            "twitcasting_client_id": "",
            "twitcasting_client_secret": "   ",
            "twitcasting_access_token": "",
        })
        cfg2 = server_config.load_twitch_config()
        self.assertEqual(cfg2["twitcasting_client_id"], "real_cid")
        self.assertEqual(cfg2["twitcasting_client_secret"], "real_secret")
        self.assertEqual(cfg2["twitcasting_access_token"], "real_token")


class TestTwitCastingManagerUnit(_IsolatedEnvMixin, unittest.TestCase):
    def setUp(self):
        self._setup_env()
        self.mgr = tc_mod.TwitCastingChatManager(start_worker=False)

    def tearDown(self):
        self._teardown_env()

    def test_unconfigured_and_disabled_make_no_external_calls(self):
        self.mgr.last_client_poll_ts = time.time()
        with mock.patch.object(self.mgr, "_api_get", side_effect=AssertionError("must not call API")):
            self._write_config({})
            self.mgr._worker_step()
            self.assertEqual(self.mgr.status, "unconfigured")

            self._write_config({
                "twitcasting_access_token": "tok",
                "twitcasting_user_id": "tester",
                "viewer_settings": {"twitcasting_enabled": False},
            })
            self.mgr._worker_step()
            self.assertEqual(self.mgr.status, "disabled")

    def test_offline_live_switch_offline_and_movie_boundaries(self):
        self._write_config({
            "twitcasting_access_token": "tok",
            "twitcasting_user_id": "caster1",
            "feed_log": {"record_off_stream_comments": True},
        })
        now = 2_000_000.0
        self.mgr.last_client_poll_ts = now

        # 1. offline (404)
        with mock.patch.object(self.mgr, "_api_get", return_value=(404, {"error": {"code": 404}}, {})):
            self.mgr._worker_step(now=now)
        self.assertEqual(self.mgr.status, "offline")
        self.assertEqual(_read_feed_entries(self.log_dir), [])

        # 2. offline -> live (新規枠: created が 10 秒前なので最初から取り込む)
        t1 = now + 20.0
        self.mgr.last_client_poll_ts = t1
        responses_live1 = [
            (200, {"movie": {"id": "1001", "title": "枠1", "is_live": True, "created": t1 - 10}}, {}),
            (200, {
                "comments": [
                    {"id": "202", "message": "2件目", "from_user": {"id": "u2", "screen_id": "s2", "name": "", "image": "javascript:alert(1)"}},
                    {"id": "201", "message": "1件目", "from_user": {"id": "u1", "screen_id": "s1", "name": "リスナー1", "image": "https://img.example.com/1.png"}},
                ]
            }, {}),
        ]
        with mock.patch.object(self.mgr, "_api_get", side_effect=responses_live1), \
             mock.patch("server.twitcasting_chat.time.time", return_value=t1):
            self.mgr._worker_step(now=t1)

        self.assertEqual(self.mgr.status, "live")
        self.assertEqual(self.mgr.movie_id, "1001")
        self.assertEqual(self.mgr.last_comment_id, "202")
        # 降順→昇順でイベント化されていること
        self.assertEqual(len(self.mgr.events), 2)
        self.assertEqual(self.mgr.events[0]["messageId"], "tc-201")
        self.assertEqual(self.mgr.events[0]["movieId"], "1001")
        self.assertEqual(self.mgr.events[0]["userName"], "リスナー1")
        self.assertEqual(self.mgr.events[0]["avatarUrl"], "https://img.example.com/1.png")
        self.assertEqual(self.mgr.events[1]["messageId"], "tc-202")
        self.assertEqual(self.mgr.events[1]["userName"], "ツイキャスユーザー")
        self.assertEqual(self.mgr.events[1]["avatarUrl"], "")

        # 3. 枠内コメントポーリングで slice_id=202 が渡されること
        t2 = t1 + 6.0
        self.mgr.last_client_poll_ts = t2
        called_paths = []

        def fake_poll(path, token):
            called_paths.append(path)
            return (200, {
                "comments": [
                    {"id": "203", "message": "新着", "from_user": {"id": "u3", "screen_id": "s3", "name": "リスナー3", "image": ""}},
                    {"id": "202", "message": "重複", "from_user": {"id": "u2", "screen_id": "s2", "name": "重複", "image": ""}},
                ]
            }, {})

        with mock.patch.object(self.mgr, "_api_get", side_effect=fake_poll):
            self.mgr._worker_step(now=t2)
        self.assertTrue(any("slice_id=202" in p for p in called_paths))
        self.assertEqual(self.mgr.last_comment_id, "203")
        self.assertEqual(len(self.mgr.events), 3)

        # 4. 30秒後の current_live で movie_id 切替 (1001 -> 1002): last_comment_id リセット・seen_ids 維持
        t3 = t1 + 31.0
        self.mgr.last_client_poll_ts = t3
        responses_switch = [
            (200, {"movie": {"id": "1002", "title": "枠2", "is_live": True, "created": t3 - 5}}, {}),
            (200, {
                "comments": [
                    {"id": "301", "message": "枠2コメ", "from_user": {"id": "u1", "screen_id": "s1", "name": "リスナー1", "image": ""}},
                    {"id": "203", "message": "旧枠重複", "from_user": {"id": "u3", "screen_id": "s3", "name": "リスナー3", "image": ""}},
                ]
            }, {}),
        ]
        with mock.patch.object(self.mgr, "_api_get", side_effect=responses_switch), \
             mock.patch("server.twitcasting_chat.time.time", return_value=t3):
            self.mgr._worker_step(now=t3)
        self.assertEqual(self.mgr.movie_id, "1002")
        self.assertEqual(self.mgr.last_comment_id, "301")
        # 203 は seen_ids で重複排除され、301 のみ追加
        self.assertEqual([e["messageId"] for e in self.mgr.events], ["tc-201", "tc-202", "tc-203", "tc-301"])
        self.assertEqual(self.mgr.events[-1]["movieId"], "1002")

        # 5. 30秒後の current_live で 404 -> offline 復帰
        t4 = t3 + 31.0
        self.mgr.last_client_poll_ts = t4
        with mock.patch.object(self.mgr, "_api_get", return_value=(404, {"error": {"code": 404}}, {})):
            self.mgr._worker_step(now=t4)
        self.assertEqual(self.mgr.status, "offline")
        self.assertEqual(self.mgr.movie_id, "")
        self.assertEqual(self.mgr.last_comment_id, "")

        # FeedLog に start -> switch -> end の枠境界が記録され、メインセッションは開いていないこと
        self.assertFalse(server_feed_log.session_open())
        entries = _read_feed_entries(self.log_dir)
        self.assertEqual(len(entries), 3)
        self.assertEqual((entries[0]["kind"], entries[0]["event"], entries[0]["movie_id"]), ("movie", "start", "1001"))
        self.assertEqual((entries[1]["kind"], entries[1]["event"], entries[1]["movie_id"], entries[1]["prev_movie_id"]), ("movie", "switch", "1002", "1001"))
        self.assertEqual((entries[2]["kind"], entries[2]["event"], entries[2]["movie_id"]), ("movie", "end", "1002"))
        self.assertTrue(all(e["platform"] == "twitcasting" and e["off_stream"] is True for e in entries))

    def test_mid_stream_first_fetch_skips_past_comments(self):
        self._write_config({
            "twitcasting_access_token": "tok",
            "twitcasting_user_id": "caster1",
        })
        now = 2_000_000.0
        self.mgr.last_client_poll_ts = now
        # idle -> live で movie.created が 10 分前（途中参加）
        responses = [
            (200, {"movie": {"id": "555", "title": "途中参加", "is_live": True, "created": now - 600}}, {}),
            (200, {
                "comments": [
                    {"id": "10", "message": "過去コメ", "from_user": {"id": "u1", "name": "A"}},
                ]
            }, {}),
        ]
        with mock.patch.object(self.mgr, "_api_get", side_effect=responses), \
             mock.patch("server.twitcasting_chat.time.time", return_value=now):
            self.mgr._worker_step(now=now)

        self.assertEqual(self.mgr.status, "live")
        self.assertEqual(len(self.mgr.events), 0)
        self.assertIn("10", self.mgr.seen_ids)
        self.assertEqual(self.mgr.last_comment_id, "10")
        self.assertFalse(self.mgr.is_first_fetch)

    def test_since_minus_one_and_token_expiring_soon(self):
        self.mgr._append_event({"event_type": "chat", "platform": "twitcasting", "messageId": "tc-1"})
        cfg_soon = {
            "twitcasting_client_id": "cid",
            "twitcasting_client_secret": "sec",
            "twitcasting_access_token": "tok",
            "twitcasting_user_id": "u1",
            "twitcasting_token_expires_at": int(time.time()) + 5 * 86400,
        }
        res = self.mgr.touch_client_poll(-1, config=cfg_soon)
        self.assertEqual(res["events"], [])
        self.assertEqual(res["latest_seq"], 1)
        self.assertTrue(res["token_expiring_soon"])

        cfg_ok = dict(cfg_soon, twitcasting_token_expires_at=int(time.time()) + 60 * 86400)
        res2 = self.mgr.touch_client_poll(0, config=cfg_ok)
        self.assertEqual(len(res2["events"]), 1)
        self.assertFalse(res2["token_expiring_soon"])

    def test_error_classification_401_403_5xx(self):
        self._write_config({
            "twitcasting_access_token": "tok",
            "twitcasting_user_id": "caster1",
        })
        now = 3_000_000.0
        self.mgr.last_client_poll_ts = now

        # 5xx は一時エラーで auth_error にならず再試行継続
        with mock.patch.object(self.mgr, "_api_get", return_value=(503, {}, {})):
            self.mgr._worker_step(now=now)
        self.assertNotEqual(self.mgr.status, "auth_error")

        # 403 code 2000 は X-RateLimit-Reset までバックオフ
        t1 = now + 20.0
        self.mgr.last_client_poll_ts = t1
        with mock.patch.object(
            self.mgr,
            "_api_get",
            return_value=(403, {"error": {"code": 2000, "message": "Execution Count Limitation"}}, {"x-ratelimit-reset": str(int(t1 + 45))}),
        ), mock.patch("server.twitcasting_chat.time.time", return_value=t1):
            self.mgr._worker_step(now=t1)
        self.assertGreaterEqual(self.mgr.rate_limit_reset_ts, t1 + 40)

        # バックオフ中は API を呼ばない
        with mock.patch.object(self.mgr, "_api_get", side_effect=AssertionError("must backoff")):
            self.mgr._worker_step(now=t1 + 10.0)

        # 403 code 2002 (Protected) は error で 60s バックオフ
        t2 = t1 + 50.0
        self.mgr.last_client_poll_ts = t2
        with mock.patch.object(
            self.mgr,
            "_api_get",
            return_value=(403, {"error": {"code": 2002, "message": "Protected"}}, {}),
        ), mock.patch("server.twitcasting_chat.time.time", return_value=t2):
            self.mgr._worker_step(now=t2)
        self.assertEqual(self.mgr.status, "error")
        self.assertIn("2002", self.mgr.error_msg)

        # 401 code 1000 は auth_error になり、以降は外部 API を一切呼ばない
        t3 = t2 + 70.0
        self.mgr.last_client_poll_ts = t3
        with mock.patch.object(
            self.mgr,
            "_api_get",
            return_value=(401, {"error": {"code": 1000, "message": "Invalid token"}}, {}),
        ):
            self.mgr._worker_step(now=t3)
        self.assertEqual(self.mgr.status, "auth_error")

        with mock.patch.object(self.mgr, "_api_get", side_effect=AssertionError("must stop after 401")):
            self.mgr._worker_step(now=t3 + 30.0)

        # force_reconnect で再試行再開できること
        self.mgr.force_reconnect()
        self.assertEqual(self.mgr.status, "idle")

    def test_force_reconnect_generation_discards_stale_response(self):
        gen = self.mgr.generation

        def slow_api(path, token):
            # 応答返却前に別スレッドから force_reconnect() が走ったケースを再現 (T1)
            self.mgr.force_reconnect()
            return (
                200,
                {"movie": {"id": "stale_999", "title": "stale", "is_live": True, "created": time.time()}},
                {"x-ratelimit-remaining": "1", "x-ratelimit-reset": str(int(time.time() + 60))},
            )

        with mock.patch.object(self.mgr, "_api_get", side_effect=slow_api):
            self.mgr._check_current_live("caster1", "tok", gen)
        self.assertEqual(self.mgr.movie_id, "")
        self.assertEqual(self.mgr.status, "idle")
        self.assertEqual(self.mgr.rate_limit_reset_ts, 0.0)

        # _ingest_comments / _append_event / _apply_rate_limit_headers も旧世代では副作用なし
        added, _ = self.mgr._ingest_comments(
            [{"id": "stale_c1", "message": "stale", "from_user": {"id": "u1", "name": "A"}}],
            movie_id="stale_999",
            first_fetch=False,
            expected_gen=gen,
        )
        self.assertEqual(added, 0)
        self.assertEqual(self.mgr.events, [])
        self.assertNotIn("stale_c1", self.mgr.seen_ids)
        self.assertEqual(self.mgr.seq, 0)
        self.assertFalse(self.mgr._append_event({"event_type": "chat"}, expected_gen=gen))
        self.mgr._apply_rate_limit_headers(
            {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(time.time() + 60))},
            force_backoff=True,
            expected_gen=gen,
        )
        self.assertEqual(self.mgr.rate_limit_reset_ts, 0.0)

    def test_error_recovery_same_movie_no_duplicate_start_and_end_recorded_on_offline(self):
        self._write_config({
            "twitcasting_access_token": "tok",
            "twitcasting_user_id": "caster1",
            "feed_log": {"record_off_stream_comments": True},
        })
        now = 4_000_000.0
        self.mgr.last_client_poll_ts = now
        self.mgr.status = "offline"

        # 1. offline -> live (movie 2001)
        with mock.patch.object(
            self.mgr,
            "_api_get",
            side_effect=[
                (200, {"movie": {"id": "2001", "title": "枠A", "is_live": True, "created": now - 5}}, {}),
                (200, {"comments": [{"id": "501", "message": "hi", "from_user": {"id": "u1", "name": "A"}}]}, {}),
            ],
        ), mock.patch("server.twitcasting_chat.time.time", return_value=now):
            self.mgr._worker_step(now=now)
        self.assertEqual(self.mgr.status, "live")
        self.assertEqual(self.mgr.movie_id, "2001")
        self.assertEqual(self.mgr.last_comment_id, "501")

        # 2. error 状態へ遷移（movie_id は保持されたまま）
        with mock.patch("server.twitcasting_chat.time.time", return_value=now):
            self.mgr._handle_api_error(403, {"error": {"code": 2001, "message": "Disabled"}}, {}, self.mgr.generation)
        self.assertEqual(self.mgr.status, "error")
        self.assertEqual(self.mgr.movie_id, "2001")

        # 3. 同一 movie_id 2001 へ復帰 -> start を重複記録しない・last_comment_id を維持
        t1 = now + 70.0
        self.mgr.last_client_poll_ts = t1
        with mock.patch.object(
            self.mgr,
            "_api_get",
            side_effect=[
                (200, {"movie": {"id": "2001", "title": "枠A継続", "is_live": True, "created": now - 5}}, {}),
                (200, {"comments": []}, {}),
            ],
        ), mock.patch("server.twitcasting_chat.time.time", return_value=t1):
            self.mgr._worker_step(now=t1)
        self.assertEqual(self.mgr.status, "live")
        self.assertEqual(self.mgr.last_comment_id, "501")
        entries_mid = _read_feed_entries(self.log_dir)
        self.assertEqual([(e["event"], e["movie_id"]) for e in entries_mid], [("start", "2001")])

        # 4. 再度 error 状態を経由して 404 (offline) -> end 境界が記録されること
        with mock.patch("server.twitcasting_chat.time.time", return_value=t1):
            self.mgr._handle_api_error(403, {"error": {"code": 2001, "message": "Disabled"}}, {}, self.mgr.generation)
        self.assertEqual(self.mgr.status, "error")
        t2 = t1 + 70.0
        self.mgr.last_client_poll_ts = t2
        with mock.patch.object(self.mgr, "_api_get", return_value=(404, {"error": {"code": 404}}, {})):
            self.mgr._worker_step(now=t2)
        self.assertEqual(self.mgr.status, "offline")
        self.assertEqual(self.mgr.movie_id, "")
        entries_end = _read_feed_entries(self.log_dir)
        self.assertEqual(
            [(e["event"], e["movie_id"]) for e in entries_end],
            [("start", "2001"), ("end", "2001")],
        )

    def test_is_protected_stream_is_treated_as_error_without_live_or_start(self):
        self._write_config({
            "twitcasting_access_token": "tok",
            "twitcasting_user_id": "caster1",
            "feed_log": {"record_off_stream_comments": True},
        })
        now = 5_000_000.0
        self.mgr.last_client_poll_ts = now
        self.mgr.status = "offline"

        # 保護配信は live に遷移せず start も記録せず error 扱い
        with mock.patch.object(
            self.mgr,
            "_api_get",
            return_value=(
                200,
                {"movie": {"id": "3001", "title": "合言葉枠", "is_live": True, "is_protected": True, "created": now}},
                {},
            ),
        ), mock.patch("server.twitcasting_chat.time.time", return_value=now):
            self.mgr._worker_step(now=now)

        self.assertEqual(self.mgr.status, "error")
        self.assertEqual(self.mgr.movie_id, "")
        self.assertIn("is_protected", self.mgr.error_msg)
        self.assertEqual(_read_feed_entries(self.log_dir), [])

    def test_inject_test_comment_event_deduplicates(self):
        info = self.mgr.inject_test_comment_event("tc-jp-chat")
        self.assertEqual(info["added"], 1)
        self.assertEqual(info["simulated_raw_count"], 3)
        self.assertEqual(info["duplicates_blocked"], 2)
        self.assertEqual(len(self.mgr.events), 1)
        self.assertEqual(self.mgr.events[0]["platform"], "twitcasting")
        self.assertEqual(self.mgr.events[0]["movieId"], "test_movie_tc")


class TestTwitCastingHttpEndpoints(_IsolatedEnvMixin, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), server_handler.UnifiedWidgetHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self._setup_env()
        self.test_mgr = tc_mod.TwitCastingChatManager(start_worker=False)
        self._orig_mgr = server_handler._TWITCASTING_MANAGER
        server_handler._TWITCASTING_MANAGER = self.test_mgr

    def tearDown(self):
        server_handler._TWITCASTING_MANAGER = self._orig_mgr
        self._teardown_env()

    def _req(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        hdrs = dict(headers or {})
        raw = None
        if body is not None:
            raw = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=raw, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read().decode("utf-8", errors="replace")
        resp_headers = dict(resp.getheaders())
        conn.close()
        return resp.status, data, resp_headers

    def test_oauth_auth_and_callback_flow(self):
        # 1. 未設定時は 400
        self._write_config({})
        status, _, _ = self._req("GET", "/api/twitcasting/auth")
        self.assertEqual(status, 400)

        # 2. 非 localhost / Origin: null は 403
        self._write_config({
            "twitcasting_client_id": "tc_cid",
            "twitcasting_client_secret": "tc_sec",
        })
        status, _, _ = self._req("GET", "/api/twitcasting/auth", headers={"Origin": "null"})
        self.assertEqual(status, 403)
        with mock.patch.object(server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False):
            status, _, _ = self._req("GET", "/api/twitcasting/auth")
            self.assertEqual(status, 403)

        # 3. 正常 302
        status, _, hdrs = self._req("GET", "/api/twitcasting/auth")
        self.assertEqual(status, 302)
        loc = hdrs.get("Location", "")
        parsed = urllib.parse.urlparse(loc)
        qs = urllib.parse.parse_qs(parsed.query)
        self.assertEqual(parsed.netloc, "apiv2.twitcasting.tv")
        self.assertEqual(parsed.path, "/oauth2/authorize")
        self.assertEqual(qs["client_id"][0], "tc_cid")
        self.assertEqual(qs["response_type"][0], "code")
        state = qs["state"][0]
        self.assertTrue(state)

        # 4. callback の Origin: null / 非 localhost 拒否 -> 403 かつ副作用なし（state 未消費・交換未呼出・トークン未保存）
        with mock.patch.object(server_handler, "_tc_exchange_code", side_effect=AssertionError("must not exchange")):
            status, _, _ = self._req(
                "GET",
                f"/api/twitcasting/callback?code=good_code&state={state}",
                headers={"Origin": "null"},
            )
            self.assertEqual(status, 403)
            with mock.patch.object(server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False):
                status, _, _ = self._req("GET", f"/api/twitcasting/callback?code=good_code&state={state}")
                self.assertEqual(status, 403)
        self.assertEqual(server_config.load_twitch_config()["twitcasting_access_token"], "")
        with server_handler._twitcasting_oauth_state_lock:
            self.assertIn(state, server_handler._pending_twitcasting_oauth_states)

        # 5. callback result=denied -> 400 かつ state 未消費・トークン未保存
        status, _, _ = self._req("GET", f"/api/twitcasting/callback?result=denied&state={state}")
        self.assertEqual(status, 400)
        self.assertEqual(server_config.load_twitch_config()["twitcasting_access_token"], "")
        with server_handler._twitcasting_oauth_state_lock:
            self.assertIn(state, server_handler._pending_twitcasting_oauth_states)

        # 5. callback state 不一致 -> 400 かつ副作用なし
        status, _, _ = self._req("GET", "/api/twitcasting/callback?code=abc&state=wrong_state")
        self.assertEqual(status, 400)
        self.assertEqual(server_config.load_twitch_config()["twitcasting_access_token"], "")

        # 6. callback 正常時 -> トークン交換 + verify_credentials + 保存 + BroadcastChannel
        with mock.patch.object(
            server_handler,
            "_tc_exchange_code",
            return_value={"access_token": "tc_new_tok", "expires_in": 15552000, "token_type": "Bearer"},
        ) as m_ex, mock.patch.object(
            server_handler,
            "_tc_verify_credentials",
            return_value={"user": {"id": "12345", "screen_id": "auto_screen", "name": "配信者A"}},
        ) as m_ver:
            status, body, _ = self._req("GET", f"/api/twitcasting/callback?code=good_code&state={state}")
        self.assertEqual(status, 200)
        self.assertIn("obs_widgets_twitcasting_auth_v1", body)
        m_ex.assert_called_once_with(
            "good_code", "tc_cid", "tc_sec", f"http://localhost:{self.port}/api/twitcasting/callback"
        )
        m_ver.assert_called_once_with("tc_new_tok")

        cfg = server_config.load_twitch_config()
        self.assertEqual(cfg["twitcasting_access_token"], "tc_new_tok")
        self.assertGreater(cfg["twitcasting_token_expires_at"], int(time.time()) + 15000000)
        self.assertEqual(cfg["twitcasting_user_id"], "auto_screen")

        # 7. state 再利用 -> 400 かつ副作用なし
        with mock.patch.object(server_handler, "_tc_exchange_code", side_effect=AssertionError("must not reuse state")):
            status, _, _ = self._req("GET", f"/api/twitcasting/callback?code=replay&state={state}")
        self.assertEqual(status, 400)

    def test_api_config_excludes_twitcasting_secrets(self):
        self._write_config({
            "twitcasting_client_id": "cid_pub",
            "twitcasting_client_secret": "super_secret_tc",
            "twitcasting_access_token": "super_token_tc",
            "twitcasting_user_id": "my_tc_id",
            "twitcasting_token_expires_at": 1999999999,
        })
        status, body, _ = self._req("GET", "/api/config")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertTrue(data["twitcasting_configured"])
        self.assertTrue(data["twitcasting_has_client_credentials"])
        self.assertEqual(data["twitcasting_user_id"], "my_tc_id")
        self.assertEqual(data["twitcasting_token_expires_at"], 1999999999)
        self.assertNotIn("twitcasting_client_secret", data)
        self.assertNotIn("twitcasting_access_token", data)
        self.assertNotIn("super_secret_tc", body)
        self.assertNotIn("super_token_tc", body)

    def test_api_config_handles_non_numeric_twitcasting_token_expires_at(self):
        for bad_val in ("invalid", "not-a-number", {}, [], True, None):
            with self.subTest(bad_val=bad_val):
                self._write_config({"twitcasting_token_expires_at": bad_val})
                status, body, _ = self._req("GET", "/api/config")
                self.assertEqual(status, 200)
                data = json.loads(body)
                self.assertEqual(data["twitcasting_token_expires_at"], 0)

    def test_reconnect_test_and_save_config_rejection_no_side_effects(self):
        self._write_config({"twitcasting_user_id": "orig_user"})

        # 非認可は 401 かつ副作用なし
        with mock.patch.object(server_handler.UnifiedWidgetHandler, "_can_write", return_value=False):
            s1, _, _ = self._req("POST", "/api/twitcasting/reconnect", {"twitcasting_user_id": "hacked"})
            s2, _, _ = self._req("POST", "/api/twitcasting/test", {"kind": "tc-jp-chat"})
        self.assertEqual(s1, 401)
        self.assertEqual(s2, 401)
        self.assertEqual(server_config.load_twitch_config()["twitcasting_user_id"], "orig_user")
        self.assertEqual(len(self.test_mgr.events), 0)

        # 不正 user_id は 400 かつ副作用なし
        s3, _, _ = self._req("POST", "/api/twitcasting/reconnect", {"twitcasting_user_id": "../evil"})
        self.assertEqual(s3, 400)
        self.assertEqual(server_config.load_twitch_config()["twitcasting_user_id"], "orig_user")

        # save-config は secret/token 書き込みを拒否
        s4, _, _ = self._req("POST", "/api/twitch/save-config", {"twitcasting_access_token": "injected"})
        self.assertEqual(s4, 400)
        self.assertEqual(server_config.load_twitch_config()["twitcasting_access_token"], "")

        # 不正 test kind は 400 かつ副作用なし
        s5, _, _ = self._req("POST", "/api/twitcasting/test", {"kind": "unknown-kind"})
        self.assertEqual(s5, 400)
        self.assertEqual(len(self.test_mgr.events), 0)

        # 正常テスト発火 → /api/twitcasting/poll で取得できる
        s6, b6, _ = self._req("POST", "/api/twitcasting/test", {"kind": "tc-en-chat"})
        self.assertEqual(s6, 200)
        info = json.loads(b6)
        self.assertEqual(info["added"], 1)
        self.assertEqual(info["duplicates_blocked"], 2)

        s7, b7, _ = self._req("GET", "/api/twitcasting/poll?since=0")
        self.assertEqual(s7, 200)
        poll_data = json.loads(b7)
        self.assertEqual(len(poll_data["events"]), 1)
        self.assertEqual(poll_data["events"][0]["platform"], "twitcasting")

    def test_module_absent_returns_404(self):
        with mock.patch.object(server_handler, "_TWITCASTING_ENABLED", False), \
             mock.patch.object(server_handler, "_TWITCASTING_MANAGER", None):
            for method, path, body in (
                ("GET", "/api/twitcasting/poll", None),
                ("GET", "/api/twitcasting/auth", None),
                ("GET", "/api/twitcasting/callback?code=x&state=y", None),
                ("POST", "/api/twitcasting/reconnect", {}),
                ("POST", "/api/twitcasting/test", {"kind": "tc-jp-chat"}),
            ):
                with self.subTest(method=method, path=path):
                    st, _, _ = self._req(method, path, body=body)
                    self.assertEqual(st, 404)


class TestTwitCastingFrontendBehavior(unittest.TestCase):
    def test_avatar_fallback_does_not_call_twitch_api_and_feed_log_tags_movie_id(self):
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node is not available")
        script = r"""
const fs = require('fs');
const vm = require('vm');
const path = require('path');

const code = fs.readFileSync(path.join(process.cwd(), 'CommentViewer/js/feed-renderer.js'), 'utf8');
const fetchCalls = [];
const feedRecords = [];

function makeEl(tag) {
  return {
    tagName: tag.toUpperCase(),
    className: '',
    style: {},
    dataset: {},
    children: [],
    textContent: '',
    innerHTML: '',
    appendChild(child) { this.children.push(child); return child; },
    removeChild(child) { this.children = this.children.filter(c => c !== child); },
    querySelectorAll() { return []; },
    remove() {},
    setAttribute() {},
    addEventListener() {},
  };
}

const stage = makeEl('div');
const ctx = {
  console,
  setTimeout,
  clearTimeout,
  setInterval: () => 0,
  URL,
  encodeURIComponent,
  AbortSignal: { timeout: () => undefined },
  Map,
  Set,
  Date,
  Promise,
  API_BASE: 'http://localhost:8080',
  stage,
  btnClearFeed: null,
  settings: { theme: 'comic', max_comments: 8, hide_after_sec: 0, read_username: false, read_alerts: false },
  VIEWER_MODE: { isStreamer: false, maxComments: null, allowAutoHide: false, allowUserLedger: false },
  document: {
    createElement: makeEl,
    createElementNS: (_ns, tag) => makeEl(tag),
    querySelectorAll: () => [],
  },
  window: {
    FeedLog: { record(rec) { feedRecords.push(rec); } },
  },
  FeedLog: { record(rec) { feedRecords.push(rec); } },
  markProcessed: () => false,
  convertCommentToJapanese: async (t) => ({ text: t, isTranslated: false, lang: 'JA' }),
  sanitizeUsernameForSpeech: (n) => n,
  enqueueTts: () => {},
  notifyForeignCommentToJimakuChan: () => {},
  setLog: () => {},
  authFetch: async (url) => { fetchCalls.push(url); return { ok: false }; },
  fetch: async (url) => { fetchCalls.push(url); return { ok: false }; },
};

vm.runInNewContext(code, ctx);

(async () => {
  // 1. TwitCasting with empty avatarUrl -> must NOT call /api/twitch/avatar
  await ctx.handleIncomingChat({
    platform: 'twitcasting',
    messageId: 'tc-900',
    movieId: 'mv_123',
    userId: 'tc_u1',
    userLogin: 'tc_screen1',
    userName: 'TCUserNoAvatar',
    avatarUrl: '',
    fragments: [{ type: 'text', text: 'hello tc' }],
  });

  // 2. TwitCasting with valid avatarUrl -> renders img and records platform + movie_id
  await ctx.handleIncomingChat({
    platform: 'twitcasting',
    messageId: 'tc-901',
    movieId: 'mv_123',
    userId: 'tc_u2',
    userLogin: 'tc_screen2',
    userName: 'TCUserWithAvatar',
    avatarUrl: 'https://img.example.com/avatar.jpg',
    fragments: [{ type: 'text', text: 'with avatar' }],
  });

  if (fetchCalls.some(u => u.includes('/api/twitch/avatar'))) {
    throw new Error('TwitCasting unexpectedly called /api/twitch/avatar: ' + JSON.stringify(fetchCalls));
  }
  if (feedRecords.length !== 2) {
    throw new Error('Expected 2 feedRecords, got ' + feedRecords.length);
  }
  if (feedRecords[0].platform !== 'twitcasting' || feedRecords[0].movie_id !== 'mv_123') {
    throw new Error('Missing platform/movie_id in feedRecord: ' + JSON.stringify(feedRecords[0]));
  }
  const secondCard = stage.children[1];
  const header = secondCard.children[0];
  const avatarEl = header.children[0];
  if (!avatarEl.children[0] || avatarEl.children[0].src !== 'https://img.example.com/avatar.jpg') {
    throw new Error('Expected avatar img to be rendered for TwitCasting');
  }
  if (ctx.resolveLedgerUserId('twitcasting', 'scr', '', 'uid_99') !== 'uid_99') {
    throw new Error('resolveLedgerUserId failed for twitcasting');
  }
  console.log('OK');
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
        proc = subprocess.run(
            [node_bin, "-e", script],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, msg=f"stderr={proc.stderr}\nstdout={proc.stdout}")
        self.assertIn("OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()

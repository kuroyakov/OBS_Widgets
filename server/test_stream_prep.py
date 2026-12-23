#!/usr/bin/env python3
"""配信準備補助ボード (Issue #191 Phase 1) 単体・HTTP 統合テスト。

実行: python3 -m unittest server/test_stream_prep.py
"""
from __future__ import annotations

import http.client
from http.server import ThreadingHTTPServer
import itertools
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from server import config as server_config  # noqa: E402
from server import handler as server_handler  # noqa: E402
from server import stream_prep  # noqa: E402
from server.youtube_live_api import YouTubeLiveApiError  # noqa: E402


def _http_request(port, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        req_headers = {"Host": f"127.0.0.1:{port}"}
        if headers:
            req_headers.update(headers)
        raw_body = b""
        if body is not None:
            if isinstance(body, (dict, list)):
                raw_body = json.dumps(body).encode("utf-8")
                req_headers.setdefault("Content-Type", "application/json")
            elif isinstance(body, str):
                raw_body = body.encode("utf-8")
            else:
                raw_body = body
        conn.request(method, path, body=raw_body if method in ("POST", "PUT", "PATCH") else None, headers=req_headers)
        resp = conn.getresponse()
        data = resp.read()
        try:
            parsed = json.loads(data.decode("utf-8")) if data else None
        except Exception:
            parsed = data.decode("utf-8", errors="replace")
        return resp.status, parsed
    finally:
        conn.close()


class TestStreamPrepCore(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.prep_file = os.path.join(self.tmpdir.name, "stream_prep.json")

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_expand_template_single_pass_and_unknown_preserved(self):
        ctx = {
            "title": "テスト {date} {category}",
            "category": "スプラ3 {end_time}",
            "end_time": "23:00",
            "date": "2026/12/23",
        }
        out = stream_prep.expand_template("【{category}】{title} ({end_time}) {date} {unknown}", ctx)
        # 1 パス置換: title 内の {date} や category 内の {end_time} は再展開されない
        self.assertEqual(
            out,
            "【スプラ3 {end_time}】テスト {date} {category} (23:00) 2026/12/23 {unknown}",
        )

    def test_resolve_category_text_priority(self):
        self.assertEqual(
            stream_prep.resolve_category_text("スプラトゥーン3", "Splatoon 3", "20"),
            "スプラトゥーン3",
        )
        self.assertEqual(
            stream_prep.resolve_category_text("", "Splatoon 3", "20"),
            "Splatoon 3",
        )
        self.assertEqual(
            stream_prep.resolve_category_text("", "", "20"),
            "ゲーム",
        )
        self.assertEqual(
            stream_prep.resolve_category_text("", "", ""),
            "",
        )

    def test_validate_expanded_title_boundaries(self):
        # Twitch 140 OK / 141 NG
        self.assertTrue(stream_prep.validate_expanded_title("twitch", "a" * 140)["ok"])
        tw_over = stream_prep.validate_expanded_title("twitch", "a" * 141)
        self.assertFalse(tw_over["ok"])
        self.assertEqual(tw_over["max_length"], 140)

        # YouTube 100 OK / 101 NG / < > NG
        self.assertTrue(stream_prep.validate_expanded_title("youtube", "あ" * 100)["ok"])
        yt_over = stream_prep.validate_expanded_title("youtube", "あ" * 101)
        self.assertFalse(yt_over["ok"])
        self.assertEqual(yt_over["max_length"], 100)
        self.assertFalse(stream_prep.validate_expanded_title("youtube", "テスト <live>")["ok"])
        self.assertFalse(stream_prep.validate_expanded_title("youtube", "テスト > live")["ok"])

        # Control chars rejected
        self.assertFalse(stream_prep.validate_expanded_title("twitch", "line1\nline2")["ok"])

        # {end_time} empty warning does not fail ok
        warn_res = stream_prep.validate_expanded_title(
            "twitch", "雑談（）", template="{title}（{end_time}）", end_time=""
        )
        self.assertTrue(warn_res["ok"])
        self.assertEqual(len(warn_res["warnings"]), 1)

        # TwitCasting copy-only allows >140 chars
        self.assertTrue(stream_prep.validate_expanded_title("twitcasting", "a" * 200)["ok"])

    def test_get_stream_prep_state_all_eight_linkage_combinations(self):
        for tw, yt, tc in itertools.product((False, True), repeat=3):
            cfg = {}
            if tw:
                cfg["client_id"] = "cid"
                cfg["access_token"] = "tok"
                cfg["channel_name"] = "mych"
            if tc:
                cfg["twitcasting_access_token"] = "tc_tok"
                cfg["twitcasting_user_id"] = "tc_uid"
                cfg["twitcasting_token_expires_at"] = 2000
            yt_status = {
                "state": "authorized" if yt else "unconfigured",
                "active": yt,
                "reauth_required": False,
                "stream_selected": yt,
                "selected_stream": {"stream_id": "s1", "title": "Main"} if yt else None,
                "last_broadcast": None,
                "categories": [{"id": "20", "title": "ゲーム"}],
            }
            st = stream_prep.get_stream_prep_state(
                stream_prep_file=self.prep_file,
                config_loader=lambda c=cfg: c,
                youtube_status_loader=lambda y=yt_status: y,
                now_fn=lambda: 1000.0,
            )
            self.assertEqual(st["platforms"]["twitch"]["linked"], tw)
            self.assertEqual(st["platforms"]["youtube"]["linked"], yt)
            self.assertEqual(st["platforms"]["twitcasting"]["linked"], tc)
            expected_linked = [p for p, flag in (("twitch", tw), ("youtube", yt), ("twitcasting", tc)) if flag]
            self.assertEqual(st["linked_platforms"], expected_linked)
            self.assertTrue(st["platforms"]["twitcasting"]["capabilities"]["copy_only"])
            self.assertFalse(st["platforms"]["twitcasting"]["needs_reauth"])

        # TwitCasting token expiry flagged as needs_reauth
        expired_st = stream_prep.get_stream_prep_state(
            stream_prep_file=self.prep_file,
            config_loader=lambda: {
                "twitcasting_access_token": "tc_tok",
                "twitcasting_user_id": "tc_uid",
                "twitcasting_token_expires_at": 500,
            },
            youtube_status_loader=lambda: {"active": False},
            now_fn=lambda: 1000.0,
        )
        self.assertTrue(expired_st["platforms"]["twitcasting"]["linked"])
        self.assertTrue(expired_st["platforms"]["twitcasting"]["needs_reauth"])

    def test_missing_file_has_no_side_effects_and_production_default_path(self):
        # T4/T7: 本番定数パス (file_path=None) をモック差し替えして検証
        with mock.patch.object(stream_prep, "STREAM_PREP_FILE", self.prep_file):
            cfg, corrupt, msg = stream_prep.load_stream_prep_config()
            self.assertFalse(corrupt)
            self.assertEqual(msg, "")
            self.assertEqual(cfg["presets"], [])
            self.assertFalse(os.path.exists(self.prep_file))

            saved = stream_prep.update_stream_prep_config({
                "templates": {"twitch": "{title}（{end_time}まで）", "youtube": "【{category}】{title}"},
                "presets": [
                    {
                        "id": "preset_splatoon3",
                        "label": "スプラ3 練習",
                        "base_title": "バンカラマッチ練習",
                        "category_label": "スプラトゥーン3",
                        "twitch_category": {"game_id": "1158884259", "game_name": "Splatoon 3"},
                        "youtube_category_id": "20",
                    }
                ],
            })
            self.assertTrue(os.path.exists(self.prep_file))
            if os.name == "posix":
                mode = stat.S_IMODE(os.stat(self.prep_file).st_mode)
                self.assertEqual(mode, 0o600)
            self.assertEqual(saved["templates"]["twitch"], "{title}（{end_time}まで）")
            self.assertEqual(saved["templates"]["twitcasting"], "{title}")
            self.assertEqual(len(saved["presets"]), 1)

    def test_corrupt_recovery_and_clean_resave_st2(self):
        # 不正 UTF-8 / 破損 JSON -> .corrupt 退避 -> 再保存で復帰
        with open(self.prep_file, "wb") as f:
            f.write(b"\xff\xfe{not json")

        cfg, corrupt, msg = stream_prep.load_stream_prep_config(self.prep_file)
        self.assertTrue(corrupt)
        self.assertTrue(bool(msg))
        self.assertEqual(cfg["presets"], [])
        self.assertFalse(os.path.exists(self.prep_file))
        corrupt_files = [n for n in os.listdir(self.tmpdir.name) if ".corrupt." in n]
        self.assertEqual(len(corrupt_files), 1)

        # 再保存後は corrupt_recovered が False に復帰
        stream_prep.update_stream_prep_config({"templates": {"twitch": "{title}"}}, file_path=self.prep_file)
        cfg2, corrupt2, msg2 = stream_prep.load_stream_prep_config(self.prep_file)
        self.assertFalse(corrupt2)
        self.assertEqual(msg2, "")
        self.assertEqual(cfg2["templates"]["twitch"], "{title}")

    def test_validation_rejection_leaves_file_untouched_st4_t7(self):
        # 初期状態なしで拒否 -> ファイル未作成のまま
        with self.assertRaises(stream_prep.StreamPrepValidationError):
            stream_prep.update_stream_prep_config({"unknown_key": 1}, file_path=self.prep_file)
        self.assertFalse(os.path.exists(self.prep_file))

        # 正常保存後に不正更新 -> 既存ファイル内容が変わらない
        stream_prep.update_stream_prep_config(
            {"templates": {"twitch": "{title} OK"}},
            file_path=self.prep_file,
        )
        with open(self.prep_file, "r", encoding="utf-8") as f:
            before = f.read()

        invalid_payloads = [
            # 重複 preset ID
            {
                "presets": [
                    {"id": "dup", "label": "A", "base_title": "a"},
                    {"id": "dup", "label": "B", "base_title": "b"},
                ]
            },
            # 不正 YouTube カテゴリ ID
            {"presets": [{"id": "p1", "label": "A", "youtube_category_id": "999"}]},
            # 不正 Twitch game_id（非数字）
            {"presets": [{"id": "p1", "label": "A", "twitch_category": {"game_id": "abc", "game_name": "X"}}]},
            # 上限超過 (>20)
            {"presets": [{"id": f"p{i}", "label": f"L{i}"} for i in range(21)]},
            # テンプレート改行
            {"templates": {"twitch": "a\nb"}},
            # 未対応プラットフォーム
            {"templates": {"nico": "{title}"}},
        ]
        for bad in invalid_payloads:
            with self.assertRaises(stream_prep.StreamPrepValidationError):
                stream_prep.update_stream_prep_config(bad, file_path=self.prep_file)
            with open(self.prep_file, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), before)

    def test_record_recent_category_dedup_and_cap(self):
        for i in range(25):
            self.assertTrue(stream_prep.record_recent_category(str(100 + i), f"Game {i}", file_path=self.prep_file))
        # 既存を再度記録すると先頭へ移動
        self.assertTrue(stream_prep.record_recent_category("110", "Game 10 Updated", file_path=self.prep_file))
        cfg, _, _ = stream_prep.load_stream_prep_config(self.prep_file)
        recent = cfg["recent_categories"]
        self.assertEqual(len(recent), stream_prep.MAX_RECENT_CATEGORIES)
        self.assertEqual(recent[0]["game_id"], "110")
        self.assertEqual(recent[0]["game_name"], "Game 10 Updated")

    def test_apply_stream_prep_partial_failure_and_retry_isolation(self):
        calls = []
        cache_invalidated = []

        def fake_tw_req(endpoint, method="GET", body=None, config=None):
            calls.append(("twitch", method, endpoint, body))
            if method == "PATCH":
                return {}, 204
            return {"data": [{"title": "バンカラ練習", "game_id": "1158884259", "game_name": "Splatoon 3"}]}, 200

        def fake_yt_fail(*args, **kwargs):
            calls.append(("youtube", args))
            raise YouTubeLiveApiError("クォータ上限", category="quota_exceeded", status_code=403, reason="quotaExceeded")

        res = stream_prep.apply_stream_prep(
            {
                "targets": ["twitch", "youtube", "twitcasting"],
                "base_title": "バンカラ練習",
                "category_label": "スプラ3",
                "end_time": "23:00",
                "date": "2026/12/23",
                "templates": {
                    "twitch": "{title}（{end_time}まで）",
                    "youtube": "【{category}】{title}",
                    "twitcasting": "{title} #{category}",
                },
                "twitch": {"game_id": "1158884259", "game_name": "Splatoon 3"},
                "youtube": {"category_id": "20", "privacy_status": "unlisted", "description": "desc"},
            },
            stream_prep_file=self.prep_file,
            config_loader=lambda: {"client_id": "cid", "access_token": "tok", "broadcaster_id": "12345"},
            twitch_req_fn=fake_tw_req,
            invalidate_twitch_status_cache=lambda: cache_invalidated.append(True),
            youtube_status_loader=lambda: {"active": True, "stream_selected": True},
            youtube_broadcast_creator=fake_yt_fail,
        )
        self.assertEqual(res["status"], "partial")
        self.assertEqual(res["results"]["twitch"]["status"], "ok")
        self.assertEqual(res["results"]["twitch"]["expanded_title"], "バンカラ練習（23:00まで）")
        self.assertEqual(res["results"]["youtube"]["status"], "error")
        self.assertEqual(res["results"]["youtube"]["error_category"], "quota_exceeded")
        self.assertTrue(res["results"]["youtube"]["transient"])
        self.assertEqual(res["results"]["twitcasting"]["status"], "skipped")
        self.assertTrue(res["results"]["twitcasting"]["copy_only"])
        self.assertEqual(res["results"]["twitcasting"]["expanded_title"], "バンカラ練習 #スプラ3")
        self.assertEqual(len(cache_invalidated), 1)

        # 失敗分（youtube のみ）を再試行: Twitch は呼ばれないこと
        calls.clear()
        res_retry = stream_prep.apply_stream_prep(
            {
                "targets": ["youtube"],
                "base_title": "バンカラ練習",
                "category_label": "スプラ3",
                "templates": {"youtube": "【{category}】{title}"},
                "youtube": {"category_id": "20", "privacy_status": "unlisted"},
            },
            stream_prep_file=self.prep_file,
            config_loader=lambda: {"client_id": "cid", "access_token": "tok", "broadcaster_id": "12345"},
            twitch_req_fn=fake_tw_req,
            youtube_status_loader=lambda: {"active": True, "stream_selected": True},
            youtube_broadcast_creator=lambda title, desc, priv, cat, **kw: {
                "broadcast_id": "bc1",
                "watch_url": "https://www.youtube.com/watch?v=bc1",
                "title": title,
            },
        )
        self.assertEqual(res_retry["status"], "ok")
        self.assertIn("youtube", res_retry["results"])
        self.assertNotIn("twitch", res_retry["results"])
        self.assertEqual(res_retry["results"]["youtube"]["broadcast_url"], "https://www.youtube.com/watch?v=bc1")
        self.assertEqual(calls, [])

    def test_apply_validation_failure_does_not_call_external_api(self):
        yt_called = []
        tw_called = []
        res = stream_prep.apply_stream_prep(
            {
                "targets": ["twitch", "youtube"],
                "base_title": "a" * 141 + "<bad>",
                "templates": {"twitch": "{title}", "youtube": "{title}"},
            },
            stream_prep_file=self.prep_file,
            config_loader=lambda: {"client_id": "cid", "access_token": "tok", "broadcaster_id": "12345"},
            twitch_req_fn=lambda *a, **kw: tw_called.append(True) or ({}, 204),
            youtube_status_loader=lambda: {"active": True, "stream_selected": True},
            youtube_broadcast_creator=lambda *a, **kw: yt_called.append(True) or {},
        )
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["results"]["twitch"]["error_category"], "invalid_input")
        self.assertEqual(res["results"]["youtube"]["error_category"], "invalid_input")
        self.assertEqual(tw_called, [])
        self.assertEqual(yt_called, [])

    def test_apply_rejects_non_object_platform_fields_without_side_effects(self):
        yt_called = []
        tw_called = []
        bad_values = ["unlisted", ["a"], 123, True, False]
        for field in ("twitch", "youtube"):
            for bad in bad_values:
                with self.assertRaises(stream_prep.StreamPrepValidationError):
                    stream_prep.apply_stream_prep(
                        {
                            "targets": ["twitch", "youtube"],
                            "base_title": "通常配信",
                            field: bad,
                        },
                        stream_prep_file=self.prep_file,
                        config_loader=lambda: {"client_id": "cid", "access_token": "tok", "broadcaster_id": "12345"},
                        twitch_req_fn=lambda *a, **kw: tw_called.append(True) or ({}, 204),
                        youtube_status_loader=lambda: {"active": True, "stream_selected": True},
                        youtube_broadcast_creator=lambda *a, **kw: yt_called.append(True) or {},
                    )
        self.assertEqual(tw_called, [])
        self.assertEqual(yt_called, [])

    def test_import_has_no_side_effects(self):
        # T7: import 時にファイル作成やスレッド起動を行わないこと
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import threading, server.stream_prep as sp; "
                "print(len(threading.enumerate()))",
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )
        self.assertEqual(proc.stdout.strip(), "1")


class TestStreamPrepHttpIntegration(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cfg_path = os.path.join(self.tmpdir.name, "twitch_config.json")
        self.prep_path = os.path.join(self.tmpdir.name, "stream_prep.json")
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "client_id": "cid",
                    "access_token": "tok",
                    "broadcaster_id": "99999",
                    "channel_name": "mych",
                    "api_token": "secret-token",
                    "title_templates": ["legacy title"],
                },
                f,
            )
        self.patches = [
            mock.patch.object(server_config, "CONFIG_FILE", self.cfg_path),
            mock.patch.object(stream_prep, "STREAM_PREP_FILE", self.prep_path),
        ]
        for p in self.patches:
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
        for p in reversed(self.patches):
            p.stop()
        server_config._CONFIG_CACHE["key"] = None
        server_config._CONFIG_CACHE["value"] = None
        self.tmpdir.cleanup()

    def test_strict_write_access_and_state_config_roundtrip(self):
        # Cross-origin & Origin: null rejected with 403
        for origin in ("https://evil.example", "null"):
            st, _ = _http_request(self.port, "GET", "/api/stream-prep/state", headers={"Origin": origin})
            self.assertEqual(st, 403)
            st2, _ = _http_request(
                self.port, "POST", "/api/stream-prep/config", body={"templates": {"twitch": "{title}"}}, headers={"Origin": origin}
            )
            self.assertEqual(st2, 403)
            st3, _ = _http_request(
                self.port, "POST", "/api/stream-prep/apply", body={"targets": ["twitch"]}, headers={"Origin": origin}
            )
            self.assertEqual(st3, 403)

        # Loopback GET state -> 200
        st, body = _http_request(self.port, "GET", "/api/stream-prep/state")
        self.assertEqual(st, 200)
        self.assertTrue(body["platforms"]["twitch"]["linked"])

        # Loopback POST config -> 200 & persisted
        st, saved = _http_request(
            self.port,
            "POST",
            "/api/stream-prep/config",
            body={
                "presets": [{"id": "p1", "label": "雑談", "base_title": "夜雑談", "category_label": "雑談"}],
                "templates": {"twitch": "{title}（{end_time}まで）"},
            },
        )
        self.assertEqual(st, 200)
        self.assertEqual(len(saved["config"]["presets"]), 1)

        # /api/config does not mix stream_prep data and preserves legacy title_templates
        st_cfg, cfg_body = _http_request(self.port, "GET", "/api/config")
        self.assertEqual(st_cfg, 200)
        self.assertEqual(cfg_body.get("title_templates"), ["legacy title"])
        self.assertNotIn("stream_prep", cfg_body)

    def test_apply_http_rejects_non_object_platform_fields(self):
        for payload in (
            {"targets": ["youtube"], "base_title": "test", "youtube": "unlisted"},
            {"targets": ["twitch"], "base_title": "test", "twitch": ["123"]},
        ):
            st, body = _http_request(self.port, "POST", "/api/stream-prep/apply", body=payload)
            self.assertEqual(st, 400)
            self.assertIn("error", body)

    def test_static_blocking_for_stream_prep_json(self):
        for method in ("GET", "HEAD"):
            for path in ("/data/stream_prep.json", "/data/stream_prep.json.corrupt.12345"):
                st, _ = _http_request(self.port, method, path)
                self.assertEqual(st, 403, f"{method} {path} must be blocked with 403")

    def test_legacy_set_category_records_recent_and_is_fail_open(self):
        def fake_tw_req(endpoint, method="GET", body=None, config=None):
            if method == "PATCH":
                return {}, 204
            return {"data": [{"title": "T", "game_id": "509658", "game_name": "Just Chatting"}]}, 200

        with mock.patch.object(server_handler, "twitch_request", side_effect=fake_tw_req):
            st, body = _http_request(
                self.port,
                "POST",
                "/api/twitch/set-category",
                body={"game_id": "509658"},
            )
            self.assertEqual(st, 200)
            self.assertEqual(body["status"], "success")
            self.assertEqual(body["channel_info"]["game_id"], "509658")

        cfg, _, _ = stream_prep.load_stream_prep_config(self.prep_path)
        self.assertEqual(cfg["recent_categories"][0]["game_id"], "509658")

        # 履歴記録が例外を投げても set-category 自体は 200 success (fail-open)
        with mock.patch.object(server_handler, "twitch_request", side_effect=fake_tw_req), \
             mock.patch.object(server_handler, "_record_stream_prep_recent_category", side_effect=OSError("disk full")):
            st2, body2 = _http_request(
                self.port,
                "POST",
                "/api/twitch/set-category",
                body={"game_id": "509658"},
            )
            self.assertEqual(st2, 200)
            self.assertEqual(body2["status"], "success")


class _FakeTimer:
    """テスト用の決定的タイマー（実時間 sleep なしで手動発火・キャンセルを検証）。"""

    def __init__(self, delay, fn, args=()):
        self.delay = delay
        self.fn = fn
        self.args = args
        self.daemon = False
        self.started = False
        self.cancelled = False

    def start(self):
        self.started = True

    def cancel(self):
        self.cancelled = True

    def fire(self):
        if not self.cancelled:
            self.fn(*self.args)


class TestStreamPrepPhase2PinnedComment(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.prep_file = os.path.join(self.tmpdir.name, "stream_prep.json")

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_backward_compat_schema_and_corrupt_element_sanitization(self):
        # Phase 1 形式（4 キーのみ）の JSON を後方互換読込
        with open(self.prep_file, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "schema_version": 1,
                    "presets": [{"id": "p1", "label": "雑談", "base_title": "夜雑談"}],
                    "templates": {"twitch": "{title}", "youtube": "{title}", "twitcasting": "{title}"},
                    "recent_categories": [],
                },
                f,
            )
        cfg, corrupt, _ = stream_prep.load_stream_prep_config(self.prep_file)
        self.assertFalse(corrupt)
        self.assertEqual(cfg["pinned_comment_presets"], [])
        self.assertEqual(cfg["pinned_comment"], {
            "enabled": False,
            "selected_preset_id": "",
            "text": "",
            "auto_pin_on_stream_start": False,
            "auto_pin_delay_sec": 5,
        })

        # 破損・不正型要素混在のサニタイズ (ST-2 / T4)
        with open(self.prep_file, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "schema_version": 1,
                    "pinned_comment_presets": [
                        {"id": "ok1", "label": "ルール", "body": "ネタバレ禁止です {title}"},
                        {"id": "bad_nl", "label": "改行あり", "body": "line1\nline2"},
                        {"id": "ok1", "label": "重複ID", "body": "重複"},
                    ],
                    "pinned_comment": {
                        "enabled": "false",  # 不正型 -> 既定 False
                        "selected_preset_id": "missing_id",  # 未存在 -> ""
                        "text": "line1\nline2",  # 改行 -> ""
                        "auto_pin_on_stream_start": 1,  # 不正型 -> 既定 False
                        "auto_pin_delay_sec": True,  # bool -> 既定 5
                    },
                },
                f,
            )
        cfg2, corrupt2, _ = stream_prep.load_stream_prep_config(self.prep_file)
        self.assertFalse(corrupt2)
        self.assertEqual(len(cfg2["pinned_comment_presets"]), 1)
        self.assertEqual(cfg2["pinned_comment_presets"][0]["body"], "ネタバレ禁止です {title}")
        self.assertFalse(cfg2["pinned_comment"]["enabled"])
        self.assertEqual(cfg2["pinned_comment"]["selected_preset_id"], "")
        self.assertEqual(cfg2["pinned_comment"]["text"], "")
        self.assertFalse(cfg2["pinned_comment"]["auto_pin_on_stream_start"])
        self.assertEqual(cfg2["pinned_comment"]["auto_pin_delay_sec"], 5)

    def test_pinned_config_validation_atomic_and_no_side_effects_on_reject(self):
        # 正常保存（Phase 1 キーと共存、遅延クランプ、プレースホルダー非展開）
        saved = stream_prep.update_stream_prep_config(
            {
                "presets": [{"id": "title_p1", "label": "雑談枠", "base_title": "雑談"}],
                "pinned_comment_presets": [
                    {"id": "pin_1", "label": "注意書き", "body": "初見歓迎 {title} {date}"},
                ],
                "pinned_comment": {
                    "enabled": True,
                    "selected_preset_id": "pin_1",
                    "text": "初見歓迎 {title} {date}",
                    "auto_pin_on_stream_start": True,
                    "auto_pin_delay_sec": 120,  # 60 へクランプ
                },
            },
            file_path=self.prep_file,
        )
        self.assertEqual(saved["pinned_comment"]["auto_pin_delay_sec"], 60)
        self.assertEqual(saved["pinned_comment"]["text"], "初見歓迎 {title} {date}")
        self.assertEqual(len(saved["presets"]), 1)

        # 部分更新で Phase 1 presets が消えないこと (T2)
        saved2 = stream_prep.update_stream_prep_config(
            {"pinned_comment": {"auto_pin_delay_sec": -10}},
            file_path=self.prep_file,
        )
        self.assertEqual(saved2["pinned_comment"]["auto_pin_delay_sec"], 0)
        self.assertTrue(saved2["pinned_comment"]["enabled"])
        self.assertEqual(len(saved2["presets"]), 1)

        # 存在しない selected_preset_id はサニタイズされ全体を落とさない
        saved3 = stream_prep.update_stream_prep_config(
            {"pinned_comment": {"selected_preset_id": "nonexistent_id"}},
            file_path=self.prep_file,
        )
        self.assertEqual(saved3["pinned_comment"]["selected_preset_id"], "")

        with open(self.prep_file, "r", encoding="utf-8") as f:
            before = f.read()

        # 拒否系（改行・制御文字・型不正・上限超過・重複ID）でファイル不変 (T3/T7/ST-4)
        bad_payloads = [
            {"pinned_comment": {"text": "line1\nline2"}},
            {"pinned_comment": {"text": "trailing\n"}},
            {"pinned_comment": {"text": "tab\tng"}},
            {"pinned_comment": {"text": "a" * 501}},
            {"pinned_comment": {"enabled": "false"}},
            {"pinned_comment": {"auto_pin_on_stream_start": 1}},
            {"pinned_comment": {"auto_pin_delay_sec": True}},
            {"pinned_comment": {"auto_pin_delay_sec": "5"}},
            {"pinned_comment": {"unknown_subkey": 1}},
            {"pinned_comment_presets": [{"id": "p1", "label": "ok", "body": "ng\nbody"}]},
            {"pinned_comment_presets": [{"id": "p1", "label": "ng\nlabel", "body": "ok"}]},
            {"pinned_comment_presets": [{"id": "p1", "label": "A", "body": "x"}, {"id": "p1", "label": "B", "body": "y"}]},
            {"pinned_comment_presets": [{"id": f"p{i}", "label": f"L{i}", "body": f"B{i}"} for i in range(21)]},
        ]
        for bad in bad_payloads:
            with self.assertRaises(stream_prep.StreamPrepValidationError):
                stream_prep.update_stream_prep_config(bad, file_path=self.prep_file)
            with open(self.prep_file, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), before)

    def test_state_reports_api_pin_true_and_phase2_limits(self):
        st = stream_prep.get_stream_prep_state(
            stream_prep_file=self.prep_file,
            config_loader=lambda: {"client_id": "cid", "access_token": "tok"},
            youtube_status_loader=lambda: {"active": False},
        )
        self.assertTrue(st["platforms"]["twitch"]["capabilities"]["api_pin"])
        self.assertFalse(st["platforms"]["youtube"]["capabilities"]["api_pin"])
        self.assertFalse(st["platforms"]["twitcasting"]["capabilities"]["api_pin"])
        self.assertEqual(st["limits"]["pinned_comment_max"], 500)
        self.assertEqual(st["limits"]["max_pinned_presets"], 20)
        self.assertEqual(st["limits"]["auto_pin_delay_min"], 0)
        self.assertEqual(st["limits"]["auto_pin_delay_max"], 60)

    def test_send_pinned_comment_two_stage_404_retry_partial_and_pin_only(self):
        worker = stream_prep.StreamPrepAutoPinWorker()
        calls = []
        sleeps = []

        # (1) 1回目 404 → リトライ 2回目 200 で成功（POST は 1 回のみ、duration_seconds なし）
        pin_attempt = {"n": 0}

        def fake_tw_retry_ok(endpoint, method="GET", body=None, config=None):
            calls.append((method, endpoint, body))
            if method == "POST" and endpoint == "chat/messages":
                return {"data": [{"message_id": "msg-100", "is_sent": True, "drop_reason": None}]}, 200
            if method == "PUT" and endpoint.startswith("chat/pins?"):
                pin_attempt["n"] += 1
                if pin_attempt["n"] == 1:
                    return {"error": "Message not found", "code": 404}, 404
                return {"status": "success"}, 200
            return {}, 500

        res = stream_prep.send_pinned_comment(
            "ネタバレ禁止 {title}",
            config_loader=lambda: {"client_id": "cid", "access_token": "secret-tok", "broadcaster_id": "555"},
            twitch_req_fn=fake_tw_retry_ok,
            sleep_fn=lambda s: sleeps.append(s),
            worker=worker,
        )
        self.assertEqual(res["status"], "ok")
        self.assertTrue(res["sent"])
        self.assertTrue(res["pinned"])
        self.assertEqual(res["message_id"], "msg-100")
        self.assertEqual(sleeps, [0.5])
        post_calls = [c for c in calls if c[0] == "POST"]
        put_calls = [c for c in calls if c[0] == "PUT"]
        self.assertEqual(len(post_calls), 1)
        self.assertEqual(post_calls[0][2]["message"], "ネタバレ禁止 {title}")
        self.assertNotIn("pin", post_calls[0][2])
        self.assertEqual(len(put_calls), 2)
        self.assertNotIn("duration_seconds", put_calls[0][1])

        # (2) 404 が上限超過（計 3 回失敗）→ partial + message_id 返却 → pin_only で復旧
        calls.clear()
        sleeps.clear()
        worker2 = stream_prep.StreamPrepAutoPinWorker()

        def fake_tw_always_404(endpoint, method="GET", body=None, config=None):
            calls.append((method, endpoint, body))
            if method == "POST":
                return {"data": [{"message_id": "msg-200", "is_sent": True, "drop_reason": None}]}, 200
            return {"error": "Message not found", "code": 404}, 404

        res_part = stream_prep.send_pinned_comment(
            "配信ルールです",
            config_loader=lambda: {"client_id": "cid", "access_token": "secret-tok", "broadcaster_id": "555"},
            twitch_req_fn=fake_tw_always_404,
            sleep_fn=lambda s: sleeps.append(s),
            worker=worker2,
        )
        self.assertEqual(res_part["status"], "partial")
        self.assertTrue(res_part["sent"])
        self.assertFalse(res_part["pinned"])
        self.assertTrue(res_part["pin_retryable"])
        self.assertEqual(res_part["message_id"], "msg-200")
        self.assertEqual(res_part["error_category"], "pin_not_found")
        self.assertEqual(sleeps, [0.5, 1.0])
        self.assertEqual(len([c for c in calls if c[0] == "POST"]), 1)
        self.assertEqual(len([c for c in calls if c[0] == "PUT"]), 3)

        # pin_only 再試行: POST は呼ばれず PUT のみ呼ばれる（409 冪等成功も確認）
        calls.clear()
        res_pin_only = stream_prep.pin_existing_comment(
            "msg-200",
            config_loader=lambda: {"client_id": "cid", "access_token": "secret-tok", "broadcaster_id": "555"},
            twitch_req_fn=lambda ep, method="GET", body=None, config=None: (
                calls.append((method, ep, body)) or ({"error": "already pinned"}, 409)
            ),
            worker=worker2,
        )
        self.assertEqual(res_pin_only["status"], "ok")
        self.assertTrue(res_pin_only["pinned"])
        self.assertTrue(res_pin_only["already_pinned"])
        self.assertEqual(len([c for c in calls if c[0] == "POST"]), 0)
        self.assertEqual(len([c for c in calls if c[0] == "PUT"]), 1)

    def test_send_pinned_comment_is_sent_false_and_t6_error_classification(self):
        worker = stream_prep.StreamPrepAutoPinWorker()
        calls = []

        # (1) HTTP 200 でも is_sent: false -> PUT せず message_dropped
        def fake_dropped(endpoint, method="GET", body=None, config=None):
            calls.append((method, endpoint))
            return {
                "data": [{
                    "message_id": "m-drop",
                    "is_sent": False,
                    "drop_reason": {"code": "slow_mode", "message": "Slow mode"},
                }]
            }, 200

        res_drop = stream_prep.send_pinned_comment(
            "テスト",
            config_loader=lambda: {"client_id": "cid", "access_token": "tok", "broadcaster_id": "555"},
            twitch_req_fn=fake_dropped,
            worker=worker,
        )
        self.assertEqual(res_drop["status"], "error")
        self.assertEqual(res_drop["error_category"], "message_dropped")
        self.assertEqual(res_drop["drop_reason_code"], "slow_mode")
        self.assertTrue(res_drop["transient"])
        self.assertEqual(len(calls), 1)

        # (2) 401 scope 不足 vs 401 トークン失効の判別 (T6)
        res_scope = stream_prep.send_pinned_comment(
            "テスト",
            config_loader=lambda: {"client_id": "cid", "access_token": "tok", "broadcaster_id": "555"},
            twitch_req_fn=lambda *a, **kw: ({"error": "Missing scope: user:write:chat", "code": 401}, 401),
            worker=worker,
        )
        self.assertEqual(res_scope["error_category"], "insufficient_scope")
        self.assertTrue(res_scope["needs_reauth"])

        res_auth = stream_prep.send_pinned_comment(
            "テスト",
            config_loader=lambda: {"client_id": "cid", "access_token": "tok", "broadcaster_id": "555"},
            twitch_req_fn=lambda *a, **kw: ({"error": "Invalid OAuth token", "code": 401}, 401),
            worker=worker,
        )
        self.assertEqual(res_auth["error_category"], "auth_error")
        self.assertTrue(res_auth["needs_reauth"])

        # (3) scope_checker 事前検出で外部チャット API 未呼出 (T7)
        api_called = []
        res_pre = stream_prep.send_pinned_comment(
            "テスト",
            config_loader=lambda: {"client_id": "cid", "access_token": "tok", "broadcaster_id": "555"},
            twitch_req_fn=lambda *a, **kw: api_called.append(True) or ({}, 200),
            scope_checker=lambda: {
                "token_valid": True,
                "missing_optional_scopes": ["user:write:chat"],
            },
            worker=worker,
        )
        self.assertEqual(res_pre["error_category"], "insufficient_scope")
        self.assertEqual(api_called, [])

    def test_auto_pin_worker_obs_events_dedup_cancellation_and_non_secret_diagnostics(self):
        timers: list[_FakeTimer] = []
        sub_cbs = {}
        unsubscribed = []

        def fake_sub(cb, event_types=None):
            self.assertEqual(set(event_types), {"stream_state_changed", "connection_state"})
            sub_cbs[1] = cb
            return 1

        def fake_unsub(sid):
            unsubscribed.append(sid)
            sub_cbs.pop(sid, None)

        secret_body = "極秘固定コメント本文_SHOULD_NOT_APPEAR_IN_DIAG"
        secret_token = "oauth_secret_token_987654321"
        stream_prep.update_stream_prep_config(
            {
                "pinned_comment": {
                    "enabled": True,
                    "text": secret_body,
                    "auto_pin_on_stream_start": True,
                    "auto_pin_delay_sec": 7,
                }
            },
            file_path=self.prep_file,
        )

        api_calls = []
        pinned_state = {"items": []}

        def fake_tw_req(endpoint, method="GET", body=None, config=None):
            api_calls.append((method, endpoint, body))
            if method == "GET" and endpoint.startswith("chat/pins?"):
                return {"data": list(pinned_state["items"])}, 200
            if method == "POST" and endpoint == "chat/messages":
                return {"data": [{"message_id": "auto-msg-1", "is_sent": True, "drop_reason": None}]}, 200
            if method == "PUT" and endpoint.startswith("chat/pins?"):
                return {"status": "success"}, 200
            return {}, 500

        worker = stream_prep.StreamPrepAutoPinWorker(
            stream_prep_file=self.prep_file,
            config_loader=lambda: {
                "client_id": "cid",
                "access_token": secret_token,
                "broadcaster_id": "777",
            },
            twitch_req_fn=fake_tw_req,
            subscribe_fn=fake_sub,
            unsubscribe_fn=fake_unsub,
            timer_factory=lambda d, fn, args=(): (timers.append(_FakeTimer(d, fn, args)) or timers[-1]),
            sleep_fn=lambda _s: None,
        )
        self.assertTrue(worker.start())
        cb = sub_cbs[1]

        # (1) STARTING / RECONNECTING では発火しない (T9)
        cb("stream_state_changed", {"epoch": 1, "state": "OBS_WEBSOCKET_OUTPUT_STARTING", "active": False})
        cb("stream_state_changed", {"epoch": 1, "state": "OBS_WEBSOCKET_OUTPUT_RECONNECTING", "active": True})
        self.assertEqual(len(timers), 0)

        # (2) STARTED 厳密一致で遅延 7 秒タイマー予約 → 発火で 1 回送信＆ピン
        cb("stream_state_changed", {"epoch": 1, "state": "OBS_WEBSOCKET_OUTPUT_STARTED", "active": True})
        self.assertEqual(len(timers), 1)
        self.assertEqual(timers[0].delay, 7)
        timers[0].fire()
        self.assertEqual([c[0] for c in api_calls], ["GET", "POST", "PUT"])
        self.assertTrue(worker.get_diagnostics()["runtime"]["session_sent"])

        # (3) 同一セッション内の再 STARTED は session_already_sent で抑止
        api_calls.clear()
        cb("stream_state_changed", {"epoch": 1, "state": "OBS_WEBSOCKET_OUTPUT_STARTED", "active": True})
        self.assertEqual(len(timers), 1)
        self.assertEqual(api_calls, [])
        self.assertEqual(worker.get_diagnostics()["entries"][-1]["skipped_reason"], "session_already_sent")

        # (4) STOPPED でセッションリセット → 次回 STARTED で発火、ただし実ピン一致なら already_pinned スキップ
        cb("stream_state_changed", {"epoch": 1, "state": "OBS_WEBSOCKET_OUTPUT_STOPPED", "active": False})
        self.assertFalse(worker.get_diagnostics()["runtime"]["session_sent"])
        pinned_state["items"] = [{"message_id": "existing-99", "message": {"text": secret_body}}]
        cb("stream_state_changed", {"epoch": 1, "state": "OBS_WEBSOCKET_OUTPUT_STARTED", "active": True})
        self.assertEqual(len(timers), 2)
        timers[1].fire()
        self.assertEqual([c[0] for c in api_calls], ["GET"])  # POST/PUT されない
        self.assertEqual(worker.get_diagnostics()["entries"][-1]["skipped_reason"], "already_pinned")
        self.assertTrue(worker.get_diagnostics()["runtime"]["session_sent"])

        # (5) タイマー待機中の切断 / epoch 変化 / 付けない変更でタイマー即破棄 (T1/T5)
        cb("stream_state_changed", {"epoch": 1, "state": "OBS_WEBSOCKET_OUTPUT_STOPPED", "active": False})
        pinned_state["items"] = []
        cb("stream_state_changed", {"epoch": 1, "state": "OBS_WEBSOCKET_OUTPUT_STARTED", "active": True})
        self.assertEqual(len(timers), 3)
        cb("connection_state", {"epoch": 2, "state": "reconnecting"})
        self.assertTrue(timers[2].cancelled)

        # (6) 「付けない」選択時は disabled_for_stream でスキップ
        stream_prep.update_stream_prep_config(
            {"pinned_comment": {"enabled": False}},
            file_path=self.prep_file,
        )
        cb("stream_state_changed", {"epoch": 2, "state": "OBS_WEBSOCKET_OUTPUT_STARTED", "active": True})
        self.assertEqual(len(timers), 3)
        self.assertEqual(worker.get_diagnostics()["entries"][-1]["skipped_reason"], "disabled_for_stream")

        # (7) 診断ログに固定コメント本文・トークンが含まれないこと、上限 50 件でリング保持
        for i in range(60):
            worker.record_diag(trigger="obs_event", outcome="ok", skipped_reason=f"pad_{i}")
        diag = worker.get_diagnostics()
        self.assertEqual(len(diag["entries"]), 50)
        dumped = json.dumps(diag, ensure_ascii=False)
        self.assertNotIn(secret_body, dumped)
        self.assertNotIn(secret_token, dumped)

        # (8) stop() で購読解除されること (監査観点 2)
        worker.stop()
        self.assertEqual(unsubscribed, [1])

    def test_auto_pin_worker_get_pins_401_scope_aborts_without_posting(self):
        timers: list[_FakeTimer] = []
        stream_prep.update_stream_prep_config(
            {
                "pinned_comment": {
                    "enabled": True,
                    "text": "固定テスト",
                    "auto_pin_on_stream_start": True,
                    "auto_pin_delay_sec": 0,
                }
            },
            file_path=self.prep_file,
        )
        calls = []

        def fake_tw_scope_err(endpoint, method="GET", body=None, config=None):
            calls.append((method, endpoint))
            return {"error": "Missing scope: moderator:manage:chat_messages", "code": 401}, 401

        worker = stream_prep.StreamPrepAutoPinWorker(
            stream_prep_file=self.prep_file,
            config_loader=lambda: {"client_id": "cid", "access_token": "tok", "broadcaster_id": "777"},
            twitch_req_fn=fake_tw_scope_err,
            timer_factory=lambda d, fn, args=(): (timers.append(_FakeTimer(d, fn, args)) or timers[-1]),
        )
        worker._on_obs_event("stream_state_changed", {"epoch": 1, "state": "OBS_WEBSOCKET_OUTPUT_STARTED"})
        self.assertEqual(len(timers), 1)
        timers[0].fire()
        # GET /helix/chat/pins で 401 スコープ不足を検知し POST /helix/chat/messages へ進まないこと
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "GET")
        self.assertEqual(worker.get_diagnostics()["entries"][-1]["error_category"], "insufficient_scope")

    def test_auto_pin_worker_msg_duplicate_safe_skip_and_manual_cancels_timer(self):
        timers: list[_FakeTimer] = []
        stream_prep.update_stream_prep_config(
            {
                "pinned_comment": {
                    "enabled": True,
                    "text": "重複チェックテスト",
                    "auto_pin_on_stream_start": True,
                    "auto_pin_delay_sec": 5,
                }
            },
            file_path=self.prep_file,
        )

        def fake_dup(endpoint, method="GET", body=None, config=None):
            if method == "GET":
                return {"data": []}, 200
            return {
                "data": [{
                    "message_id": "",
                    "is_sent": False,
                    "drop_reason": {"code": "msg_duplicate", "message": "Duplicate"},
                }]
            }, 200

        worker = stream_prep.StreamPrepAutoPinWorker(
            stream_prep_file=self.prep_file,
            config_loader=lambda: {"client_id": "cid", "access_token": "tok", "broadcaster_id": "777"},
            twitch_req_fn=fake_dup,
            timer_factory=lambda d, fn, args=(): (timers.append(_FakeTimer(d, fn, args)) or timers[-1]),
        )
        worker._on_obs_event("stream_state_changed", {"epoch": 1, "state": "OBS_WEBSOCKET_OUTPUT_STARTED"})
        timers[0].fire()
        self.assertEqual(worker.get_diagnostics()["entries"][-1]["skipped_reason"], "msg_duplicate")
        self.assertTrue(worker.get_diagnostics()["runtime"]["session_sent"])

        # リセット後に予約したタイマーは手動送信成功で即キャンセルされる
        worker._on_obs_event("stream_state_changed", {"epoch": 1, "state": "OBS_WEBSOCKET_OUTPUT_STOPPED"})
        worker._on_obs_event("stream_state_changed", {"epoch": 1, "state": "OBS_WEBSOCKET_OUTPUT_STARTED"})
        self.assertEqual(len(timers), 2)
        self.assertFalse(timers[1].cancelled)

        res_manual = stream_prep.send_pinned_comment(
            "手動送信",
            config_loader=lambda: {"client_id": "cid", "access_token": "tok", "broadcaster_id": "777"},
            twitch_req_fn=lambda ep, method="GET", body=None, config=None: (
                ({"data": [{"message_id": "m-man", "is_sent": True}]}, 200)
                if method == "POST"
                else ({"status": "success"}, 200)
            ),
            worker=worker,
        )
        self.assertEqual(res_manual["status"], "ok")
        self.assertTrue(timers[1].cancelled)
        self.assertTrue(worker.get_diagnostics()["runtime"]["session_sent"])


class TestStreamPrepPhase2HttpIntegration(unittest.TestCase):
    def setUp(self):
        stream_prep._AUTO_PIN_WORKER.reset_for_tests()
        server_handler._invalidate_twitch_status_cache()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cfg_path = os.path.join(self.tmpdir.name, "twitch_config.json")
        self.prep_path = os.path.join(self.tmpdir.name, "stream_prep.json")
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "client_id": "cid",
                    "access_token": "secret-access-token-xyz",
                    "broadcaster_id": "99999",
                    "channel_name": "mych",
                    "api_token": "secret-token",
                },
                f,
            )
        self.patches = [
            mock.patch.object(server_config, "CONFIG_FILE", self.cfg_path),
            mock.patch.object(stream_prep, "STREAM_PREP_FILE", self.prep_path),
        ]
        for p in self.patches:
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
        for p in reversed(self.patches):
            p.stop()
        server_config._CONFIG_CACHE["key"] = None
        server_config._CONFIG_CACHE["value"] = None
        server_handler._invalidate_twitch_status_cache()
        stream_prep._AUTO_PIN_WORKER.reset_for_tests()
        self.tmpdir.cleanup()

    def test_phase2_endpoints_strict_write_access_and_json_guard(self):
        for origin in ("https://evil.example", "null"):
            st1, _ = _http_request(
                self.port, "GET", "/api/stream-prep/pinned-comment/auth-status", headers={"Origin": origin}
            )
            self.assertEqual(st1, 403)
            st2, _ = _http_request(
                self.port, "GET", "/api/stream-prep/diagnostics", headers={"Origin": origin}
            )
            self.assertEqual(st2, 403)
            st3, _ = _http_request(
                self.port,
                "POST",
                "/api/stream-prep/pinned-comment/send",
                body={"mode": "send_and_pin", "text": "hi"},
                headers={"Origin": origin},
            )
            self.assertEqual(st3, 403)

        # 不正 JSON ボディは 400
        st_bad, _ = _http_request(
            self.port,
            "POST",
            "/api/stream-prep/pinned-comment/send",
            body="{broken",
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_bad, 400)

    def test_twitch_auth_requests_required_plus_optional_scopes(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("GET", "/api/twitch/auth", headers={"Host": f"127.0.0.1:{self.port}"})
            resp = conn.getresponse()
            resp.read()
            self.assertEqual(resp.status, 302)
            location = resp.getheader("Location") or ""
        finally:
            conn.close()

        import urllib.parse
        parsed = urllib.parse.urlparse(location)
        params = urllib.parse.parse_qs(parsed.query)
        scopes = params.get("scope", [""])[0].split()
        for req_s in server_config.REQUIRED_SCOPES:
            self.assertIn(req_s, scopes)
        for opt_s in server_config.OPTIONAL_PINNED_COMMENT_SCOPES:
            self.assertIn(opt_s, scopes)

    def test_auth_status_cache_refresh_and_send_diagnostics_roundtrip(self):
        validate_calls = []

        def fake_validate(_cfg):
            validate_calls.append(True)
            if len(validate_calls) == 1:
                return {
                    "valid": True,
                    "scopes": list(server_config.REQUIRED_SCOPES),
                    "missing_scopes": [],
                    "missing_optional_scopes": list(server_config.OPTIONAL_PINNED_COMMENT_SCOPES),
                    "pinned_comment_authorized": False,
                }
            return {
                "valid": True,
                "scopes": list(server_config.REQUIRED_SCOPES) + list(server_config.OPTIONAL_PINNED_COMMENT_SCOPES),
                "missing_scopes": [],
                "missing_optional_scopes": [],
                "pinned_comment_authorized": True,
            }

        with mock.patch.object(server_handler, "validate_twitch_token", side_effect=fake_validate):
            # 1 回目: 任意スコープ不足
            st1, body1 = _http_request(self.port, "GET", "/api/stream-prep/pinned-comment/auth-status")
            self.assertEqual(st1, 200)
            self.assertTrue(body1["linked"])
            self.assertTrue(body1["token_valid"])
            self.assertFalse(body1["pinned_comment_authorized"])
            self.assertEqual(body1["missing_optional_scopes"], ["user:write:chat", "moderator:manage:chat_messages"])
            self.assertEqual(len(validate_calls), 1)

            # 2 回目: キャッシュヒット（validate 未呼出）
            st2, body2 = _http_request(self.port, "GET", "/api/stream-prep/pinned-comment/auth-status")
            self.assertEqual(st2, 200)
            self.assertTrue(body2["cached"])
            self.assertEqual(len(validate_calls), 1)

            # キャッシュ有効中に send を呼ぶと外部チャット API を叩かず insufficient_scope で拒否
            with mock.patch.object(stream_prep, "twitch_request") as mock_tw:
                st_rej, body_rej = _http_request(
                    self.port,
                    "POST",
                    "/api/stream-prep/pinned-comment/send",
                    body={"mode": "send_and_pin", "text": "極秘本文テスト"},
                )
                self.assertEqual(st_rej, 200)
                self.assertEqual(body_rej["error_category"], "insufficient_scope")
                mock_tw.assert_not_called()

            # ?refresh=1 でキャッシュバイパスして認可済みへ復帰
            st3, body3 = _http_request(self.port, "GET", "/api/stream-prep/pinned-comment/auth-status?refresh=1")
            self.assertEqual(st3, 200)
            self.assertTrue(body3["pinned_comment_authorized"])
            self.assertEqual(body3["missing_optional_scopes"], [])
            self.assertEqual(len(validate_calls), 2)

        # 認可済み状態で手動 2 段階送信 -> OK & 診断ログは非秘密
        def fake_tw_ok(endpoint, method="GET", body=None, config=None):
            if method == "POST":
                return {"data": [{"message_id": "http-msg-1", "is_sent": True, "drop_reason": None}]}, 200
            return {"status": "success"}, 200

        with mock.patch.object(stream_prep, "twitch_request", side_effect=fake_tw_ok):
            st_send, body_send = _http_request(
                self.port,
                "POST",
                "/api/stream-prep/pinned-comment/send",
                body={"mode": "send_and_pin", "text": "極秘本文テスト"},
            )
            self.assertEqual(st_send, 200)
            self.assertEqual(body_send["status"], "ok")
            self.assertEqual(body_send["message_id"], "http-msg-1")

        st_diag, body_diag = _http_request(self.port, "GET", "/api/stream-prep/diagnostics")
        self.assertEqual(st_diag, 200)
        self.assertTrue(body_diag["runtime"]["session_sent"])
        self.assertEqual(body_diag["runtime"]["last_message_id"], "http-msg-1")
        dumped = json.dumps(body_diag, ensure_ascii=False)
        self.assertNotIn("極秘本文テスト", dumped)
        self.assertNotIn("secret-access-token-xyz", dumped)

    def test_save_config_invalidates_pinned_auth_cache_and_optional_modules_lifecycle(self):
        validate_calls = []

        def fake_validate(cfg):
            validate_calls.append(cfg.get("access_token"))
            tok = cfg.get("access_token")
            authorized = tok == "new-authorized-token"
            return {
                "valid": True,
                "user_id": "99999",
                "scopes": (
                    list(server_config.REQUIRED_SCOPES) + list(server_config.OPTIONAL_PINNED_COMMENT_SCOPES)
                    if authorized
                    else list(server_config.REQUIRED_SCOPES)
                ),
                "missing_scopes": [],
                "missing_optional_scopes": [] if authorized else list(server_config.OPTIONAL_PINNED_COMMENT_SCOPES),
                "pinned_comment_authorized": authorized,
            }

        with mock.patch.object(server_handler, "validate_twitch_token", side_effect=fake_validate):
            st1, b1 = _http_request(self.port, "GET", "/api/stream-prep/pinned-comment/auth-status")
            self.assertEqual(st1, 200)
            self.assertFalse(b1["pinned_comment_authorized"])

            # /api/twitch/save-config でトークン更新するとキャッシュが無効化され、refresh=1 なしでも再検証される
            st_save, _ = _http_request(
                self.port,
                "POST",
                "/api/twitch/save-config",
                body={"access_token": "new-authorized-token"},
            )
            self.assertEqual(st_save, 200)

            st2, b2 = _http_request(self.port, "GET", "/api/stream-prep/pinned-comment/auth-status")
            self.assertEqual(st2, 200)
            self.assertTrue(b2["pinned_comment_authorized"])
            self.assertFalse(b2["cached"])

        # start_optional_modules / stop_optional_modules の対称配線確認（OBS Hub の後で開始、前で停止）
        order = []
        with mock.patch.object(server_handler, "_OBS_HUB_ENABLED", True), \
             mock.patch.object(server_handler, "_start_obs_hub", side_effect=lambda: order.append("start_obs")), \
             mock.patch.object(server_handler, "_stop_obs_hub", side_effect=lambda: order.append("stop_obs")), \
             mock.patch.object(server_handler, "_STREAM_PREP_ENABLED", True), \
             mock.patch.object(server_handler, "_start_stream_prep_auto_pin", side_effect=lambda: order.append("start_sp")), \
             mock.patch.object(server_handler, "_stop_stream_prep_auto_pin", side_effect=lambda: order.append("stop_sp")), \
             mock.patch.object(server_handler, "_AWAY_REACTORS_ENABLED", False), \
             mock.patch.object(server_handler, "_AWAY_STATE_ENABLED", False), \
             mock.patch.object(server_handler, "_SUBTITLE_MUTE_LINK_ENABLED", False), \
             mock.patch.object(server_handler, "_CHATCANVAS_ENABLED", False):
            server_handler.start_optional_modules()
            server_handler.stop_optional_modules()
        self.assertEqual(order, ["start_obs", "start_sp", "stop_sp", "stop_obs"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

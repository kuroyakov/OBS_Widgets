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


if __name__ == "__main__":
    unittest.main(verbosity=2)

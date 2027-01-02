"""CommentViewer ユーザー台帳・YouTube authorChannelId・管理ページ配信のテスト。"""
from __future__ import annotations

import http.client
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

from server import comment_viewer_users as ledger
from server import handler as srv_handler
from server.youtube_chat import YouTubeLiveChatManager


class TestCommentViewerUsersUnit(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.users_file = os.path.join(self.tmpdir.name, "comment_viewer_users.json")
        ledger.clear_seen_message_ids_for_test()

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_record_visit_creates_updates_and_deduplicates(self):
        entry1, dedup1 = ledger.record_visit(
            "Twitch", " Alice_TW ", "Alice", "msg-1", users_file=self.users_file
        )
        self.assertFalse(dedup1)
        self.assertEqual(entry1["platform"], "twitch")
        self.assertEqual(entry1["user_id"], "alice_tw")
        self.assertEqual(entry1["display_name"], "Alice")
        self.assertEqual(entry1["comment_count"], 1)

        # 同じ message_id は重複排除される
        entry_dup, dedup2 = ledger.record_visit(
            "twitch", "alice_tw", "Alice", "msg-1", users_file=self.users_file
        )
        self.assertTrue(dedup2)
        self.assertEqual(entry_dup["comment_count"], 1)

        # 呼び方を登録したあとに再来訪しても call_name / memo が保持される
        ledger.upsert_user(
            "twitch", "alice_tw", call_name="ありすさん", memo="常連", users_file=self.users_file
        )
        entry2, dedup3 = ledger.record_visit(
            "twitch", "ALICE_TW", "AliceNew", "msg-2", users_file=self.users_file
        )
        self.assertFalse(dedup3)
        self.assertEqual(entry2["comment_count"], 2)
        self.assertEqual(entry2["display_name"], "AliceNew")
        self.assertEqual(entry2["call_name"], "ありすさん")
        self.assertEqual(entry2["memo"], "常連")

    def test_validation_rejects_invalid_inputs_without_side_effects(self):
        with self.assertRaises(ValueError):
            ledger.record_visit("discord", "u1", users_file=self.users_file)
        with self.assertRaises(ValueError):
            ledger.record_visit("twitch", "   ", users_file=self.users_file)
        with self.assertRaises(ValueError):
            ledger.upsert_user("youtube", "UC123", call_name=123, users_file=self.users_file)
        self.assertFalse(os.path.exists(self.users_file))

    def test_corrupt_json_file_is_backed_up_and_tolerated(self):
        with open(self.users_file, "w", encoding="utf-8") as f:
            f.write("{broken json")
        self.assertEqual(ledger.list_users(users_file=self.users_file), [])
        self.assertFalse(os.path.exists(self.users_file))
        backups = [n for n in os.listdir(self.tmpdir.name) if n.startswith("comment_viewer_users.json.corrupt.")]
        self.assertEqual(len(backups), 1)

    def test_upsert_list_and_delete(self):
        ledger.upsert_user("youtube", "UC_1", call_name="ゆーちゅーぶさん", display_name="YT1", users_file=self.users_file)
        users = ledger.list_users(users_file=self.users_file)
        self.assertEqual(len(users), 1)
        self.assertEqual(users[0]["call_name"], "ゆーちゅーぶさん")

        self.assertTrue(ledger.delete_user("youtube", "UC_1", users_file=self.users_file))
        self.assertFalse(ledger.delete_user("youtube", "UC_1", users_file=self.users_file))
        self.assertEqual(ledger.list_users(users_file=self.users_file), [])

    def test_twitcasting_platform_visit_upsert_and_delete(self):
        entry, dedup = ledger.record_visit(
            "TwitCasting", "c:SampleUser_TC", "サンプルTC", "tc-1001", users_file=self.users_file
        )
        self.assertFalse(dedup)
        self.assertEqual(entry["platform"], "twitcasting")
        self.assertEqual(entry["user_id"], "c:SampleUser_TC")
        self.assertEqual(entry["display_name"], "サンプルTC")
        self.assertEqual(entry["comment_count"], 1)

        updated = ledger.upsert_user(
            "twitcasting", "c:SampleUser_TC", call_name="てぃーしーさん", memo="キャス常連", users_file=self.users_file
        )
        self.assertEqual(updated["call_name"], "てぃーしーさん")
        self.assertEqual(updated["memo"], "キャス常連")

        self.assertTrue(ledger.delete_user("twitcasting", "c:SampleUser_TC", users_file=self.users_file))
        self.assertEqual(ledger.list_users(users_file=self.users_file), [])


class TestYouTubeAuthorChannelId(unittest.TestCase):
    def test_parse_actions_extracts_author_channel_id(self):
        poller = YouTubeLiveChatManager()
        actions = [
            {
                "addChatItemAction": {
                    "item": {
                        "liveChatTextMessageRenderer": {
                            "id": "m1",
                            "authorName": {"simpleText": "TestYT"},
                            "authorExternalChannelId": "UC_TEST_123",
                            "message": {"runs": [{"text": "hello"}]},
                        }
                    }
                }
            },
            {
                "addChatItemAction": {
                    "item": {
                        "liveChatPaidMessageRenderer": {
                            "id": "m2",
                            "authorName": {"simpleText": "SupaYT"},
                            "authorExternalChannelId": "UC_SUPA_456",
                            "purchaseAmountText": {"simpleText": "¥500"},
                            "message": {"runs": [{"text": "nice"}]},
                        }
                    }
                }
            },
        ]
        added = poller._ingest_actions(actions, first_fetch=False)
        self.assertEqual(added, 2)
        events = list(poller.events)
        self.assertEqual(events[0]["authorChannelId"], "UC_TEST_123")
        self.assertEqual(events[1]["authorChannelId"], "UC_SUPA_456")


class TestCommentViewerUsersHttpApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmpdir = tempfile.TemporaryDirectory()
        cls.users_file = os.path.join(cls.tmpdir.name, "comment_viewer_users.json")
        cls.orig_users_file = ledger.USERS_FILE
        ledger.USERS_FILE = cls.users_file
        ledger.clear_seen_message_ids_for_test()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), srv_handler.UnifiedWidgetHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        ledger.USERS_FILE = cls.orig_users_file
        cls.tmpdir.cleanup()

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
        conn.close()
        return resp.status, data

    def test_crud_and_auth_boundary(self):
        # 1. トークン必須（非ローカル扱い時）は GET / POST とも 401 かつ副作用なし
        with mock.patch.object(srv_handler.UnifiedWidgetHandler, "_can_write", return_value=False):
            status, _ = self._req("GET", "/api/comment-viewer/users")
            self.assertEqual(status, 401)
            status, _ = self._req(
                "POST",
                "/api/comment-viewer/users/update",
                {"platform": "twitch", "user_id": "denied_user", "call_name": "だめ"},
            )
            self.assertEqual(status, 401)
            status, _ = self._req(
                "POST",
                "/api/comment-viewer/users/visit",
                {"platform": "twitch", "user_id": "denied_user"},
            )
            self.assertEqual(status, 401)
            status, _ = self._req(
                "POST",
                "/api/comment-viewer/users/delete",
                {"platform": "twitch", "user_id": "denied_user"},
            )
            self.assertEqual(status, 401)
        self.assertEqual(ledger.list_users(users_file=self.users_file), [])

        # 不正入力は 400
        status, _ = self._req("POST", "/api/comment-viewer/users/visit", {"platform": "invalid", "user_id": "u1"})
        self.assertEqual(status, 400)
        status, _ = self._req("POST", "/api/comment-viewer/users/delete", {"platform": "twitch", "user_id": ""})
        self.assertEqual(status, 400)

        # 2. 正常登録・一覧・削除
        status, body = self._req(
            "POST",
            "/api/comment-viewer/users/update",
            {"platform": "twitch", "user_id": "ok_user", "call_name": "おけさん", "memo": "テスト"},
        )
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["ok"])

        status, body = self._req("GET", "/api/comment-viewer/users")
        self.assertEqual(status, 200)
        users = json.loads(body)["users"]
        self.assertEqual(len(users), 1)
        self.assertEqual(users[0]["call_name"], "おけさん")

        status, body = self._req(
            "POST",
            "/api/comment-viewer/users/delete",
            {"platform": "twitch", "user_id": "ok_user"},
        )
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["deleted"])

    def test_static_pages_and_ledger_file_protection(self):
        status, _ = self._req("GET", "/comment_viewer_users.json")
        self.assertEqual(status, 403)

        status, body = self._req("GET", "/CommentViewer/settings.html")
        self.assertEqual(status, 200)
        self.assertIn("ユーザー台帳", body)

        status, body = self._req("GET", "/CommentViewer/index.html")
        self.assertEqual(status, 200)
        self.assertNotIn('id="hud-panel"', body)

    def test_viewer_status_report_and_get(self):
        # 未認証 POST /api/comment-viewer/status は 401
        with mock.patch.object(srv_handler.UnifiedWidgetHandler, "_can_write", return_value=False):
            status, _ = self._req("POST", "/api/comment-viewer/status", {"irc": "ok"})
            self.assertEqual(status, 401)

        # ホワイトリスト外のステータス値は 400 かつ部分更新されない
        status, _ = self._req("POST", "/api/comment-viewer/status", {"irc": "ok", "eventsub": "bogus"})
        self.assertEqual(status, 400)
        status, _ = self._req("POST", "/api/comment-viewer/status", {"scope_warning": "false"})
        self.assertEqual(status, 400)

        status, body = self._req(
            "POST",
            "/api/comment-viewer/status",
            {"irc": "ok", "eventsub": "ok", "voicevox": "warn", "translate": "ok", "scope_warning": False},
        )
        self.assertEqual(status, 200)
        status, body = self._req("GET", "/api/comment-viewer/status")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertTrue(data["alive"])
        self.assertEqual(data["irc"], "ok")
        self.assertEqual(data["eventsub"], "ok")

        # TTL 期限切れで alive=False, stale=True
        with srv_handler._comment_viewer_status_lock:
            srv_handler._comment_viewer_status["updated_at"] = time.time() - 60.0
        status, body = self._req("GET", "/api/comment-viewer/status")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertFalse(data["alive"])
        self.assertTrue(data["stale"])

        # .corrupt.* 静的アクセスは 403 遮断
        status, _ = self._req("GET", "/comment_viewer_users.json.corrupt.123")
        self.assertEqual(status, 403)

        # /api/comment-viewer/command の 401 / 400 / 200
        with mock.patch.object(srv_handler.UnifiedWidgetHandler, "_can_write", return_value=False):
            status, _ = self._req("POST", "/api/comment-viewer/command", {"type": "clear_feed"})
            self.assertEqual(status, 401)
        status, _ = self._req("POST", "/api/comment-viewer/command", {"type": "invalid_cmd"})
        self.assertEqual(status, 400)

        # コマンド送信が status に反映される
        status, body = self._req("POST", "/api/comment-viewer/command", {"type": "test_trigger", "testKind": "jp-chat"})
        self.assertEqual(status, 200)
        status, body = self._req("GET", "/api/comment-viewer/status")
        self.assertEqual(status, 200)
        cmds = json.loads(body)["commands"]
        self.assertTrue(any(c["type"] == "test_trigger" and c["testKind"] == "jp-chat" for c in cmds))

    def test_viewer_settings_seq_only_increments_on_valid_save(self):
        status, body = self._req("GET", "/api/comment-viewer/status")
        self.assertEqual(status, 200)
        seq_before = json.loads(body)["viewer_settings_seq"]

        # バリデーション失敗時は seq が増えない
        status, _ = self._req(
            "POST",
            "/api/twitch/save-config",
            {"viewer_settings": {"voicevox_url": "ftp://invalid.example"}},
        )
        self.assertEqual(status, 400)
        status, body = self._req("GET", "/api/comment-viewer/status")
        self.assertEqual(json.loads(body)["viewer_settings_seq"], seq_before)

        # 正常保存時は seq が増える
        status, _ = self._req(
            "POST",
            "/api/twitch/save-config",
            {"viewer_settings": {"theme": "comic"}},
        )
        self.assertEqual(status, 200)
        status, body = self._req("GET", "/api/comment-viewer/status")
        self.assertEqual(json.loads(body)["viewer_settings_seq"], seq_before + 1)

    def test_hide_emote_only_default_compat_strict_bool_and_partial_merge(self):
        from server import config as srv_config

        # 本番定数と twitch_config.example.json の既定値確認 (T7)
        self.assertIs(srv_config.DEFAULT_COMMENT_VIEWER_SETTINGS["hide_emote_only"], False)
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(repo_root, "twitch_config.example.json"), "r", encoding="utf-8") as f:
            example_cfg = json.load(f)
        self.assertIs(example_cfg["viewer_settings"]["hide_emote_only"], False)

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_cfg_path = os.path.join(tmpdir, "twitch_config.json")
            # 1. 既存設定ファイルに hide_emote_only キーが無い場合も既定 False で後方互換
            initial_payload = {
                "channel_name": "test_channel",
                "viewer_settings": {"theme": "default", "tts_enabled": True},
            }
            with open(tmp_cfg_path, "w", encoding="utf-8") as f:
                json.dump(initial_payload, f)

            orig_cache = dict(srv_config._CONFIG_CACHE)
            def _reset_cache():
                srv_config._CONFIG_CACHE["key"] = None
                srv_config._CONFIG_CACHE["value"] = None
                srv_config._CONFIG_CACHE["status"] = None
                srv_config._CONFIG_CACHE["explicit_enabled_widgets"] = None

            try:
                with mock.patch.object(srv_config, "CONFIG_FILE", tmp_cfg_path):
                    _reset_cache()
                    loaded = srv_config.load_twitch_config()
                    self.assertIs(loaded["viewer_settings"]["hide_emote_only"], False)

                    status, body = self._req("GET", "/api/config")
                    self.assertEqual(status, 200)
                    self.assertIs(json.loads(body)["viewer_settings"]["hide_emote_only"], False)

                    # 2. 非 bool 破損値がファイルに入っていた場合もロード時は安全側 False (T3/T4)
                    for corrupt_val in ("false", "true", 1, None, []):
                        with open(tmp_cfg_path, "w", encoding="utf-8") as f:
                            json.dump({"viewer_settings": {"hide_emote_only": corrupt_val}}, f)
                        _reset_cache()
                        loaded_corrupt = srv_config.load_twitch_config()
                        self.assertIs(
                            loaded_corrupt["viewer_settings"]["hide_emote_only"],
                            False,
                            f"corrupt value {corrupt_val!r} should sanitize to False",
                        )

                    # 正常な初期ファイルへ戻す
                    with open(tmp_cfg_path, "w", encoding="utf-8") as f:
                        json.dump(initial_payload, f)
                    _reset_cache()
                    with open(tmp_cfg_path, "r", encoding="utf-8") as f:
                        before_raw = f.read()

                    status, body = self._req("GET", "/api/comment-viewer/status")
                    self.assertEqual(status, 200)
                    seq_before = json.loads(body)["viewer_settings_seq"]

                    # 3. save-config へ非 bool を渡すと 400 拒否・ファイル不変・seq 不変 (T3/T7)
                    for bad_val in ("false", "true", 1, 0, None, []):
                        status, err_body = self._req(
                            "POST",
                            "/api/twitch/save-config",
                            {"viewer_settings": {"hide_emote_only": bad_val}},
                        )
                        self.assertEqual(status, 400, f"non-bool {bad_val!r} must be rejected with 400")
                        self.assertIn("hide_emote_only", json.loads(err_body).get("error", ""))
                        with open(tmp_cfg_path, "r", encoding="utf-8") as f:
                            self.assertEqual(f.read(), before_raw)
                        status, st_body = self._req("GET", "/api/comment-viewer/status")
                        self.assertEqual(json.loads(st_body)["viewer_settings_seq"], seq_before)

                    # save_twitch_config 直接呼び出しでも非 bool は ValueError で拒否されること
                    with self.assertRaises(ValueError):
                        srv_config.save_twitch_config(
                            {"viewer_settings": {"hide_emote_only": "false"}},
                            raise_on_error=True,
                        )

                    # 4. 正常 bool (True) 保存時は 200・ファイル保存・seq +1・GET /api/config に反映
                    status, _ = self._req(
                        "POST",
                        "/api/twitch/save-config",
                        {"viewer_settings": {"hide_emote_only": True}},
                    )
                    self.assertEqual(status, 200)
                    status, st_body = self._req("GET", "/api/comment-viewer/status")
                    self.assertEqual(json.loads(st_body)["viewer_settings_seq"], seq_before + 1)
                    status, cfg_body = self._req("GET", "/api/config")
                    self.assertEqual(status, 200)
                    self.assertIs(json.loads(cfg_body)["viewer_settings"]["hide_emote_only"], True)

                    # 5. Admin 側からの部分更新 ({ viewer_settings: { theme } }) でも hide_emote_only が保持される (T2)
                    status, _ = self._req(
                        "POST",
                        "/api/twitch/save-config",
                        {"viewer_settings": {"theme": "comic"}},
                    )
                    self.assertEqual(status, 200)
                    status, cfg_body = self._req("GET", "/api/config")
                    vs_after = json.loads(cfg_body)["viewer_settings"]
                    self.assertEqual(vs_after["theme"], "comic")
                    self.assertIs(vs_after["hide_emote_only"], True)
            finally:
                srv_config._CONFIG_CACHE.clear()
                srv_config._CONFIG_CACHE.update(orig_cache)

    def test_hud_less_core_js_boots_without_errors(self):
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node is not installed in PATH")
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        script = r"""
const fs = require('fs');
const vm = require('vm');
const path = require('path');
const root = process.argv[1];
const stageEl = { classList: { remove(){}, add(){}, contains(){ return false; } }, innerHTML: '', appendChild(){}, children: [] };
const ctx = {
  console,
  setTimeout: () => 0, clearTimeout: () => {}, setInterval: () => 0, clearInterval: () => {},
  URLSearchParams, URL, AbortController, Promise, Map, Set,
  WebSocket: function() { return { readyState: 3, close(){}, send(){} }; },
  window: {
    location: { protocol: 'http:', search: '' },
    addEventListener(){},
    OBSWidgetsClient: { createManagedObsClient: () => ({ connect(){}, disconnect(){}, call: async () => ({}) }) }
  },
  document: {
    getElementById: (id) => (id === 'viewer-stage' ? stageEl : null),
    querySelectorAll: () => [],
    querySelector: () => null,
    body: { classList: { remove(){}, add(){} } },
    createElement: () => ({ className: '', style: {}, appendChild(){}, setAttribute(){} })
  },
  localStorage: { getItem: () => null, setItem(){}, removeItem(){} },
  fetch: async () => ({ ok: false, status: 404, json: async () => ({}) }),
  authFetch: async () => ({ ok: false, status: 404, json: async () => ({}) }),
  BroadcastChannel: function() { return { postMessage(){}, close(){} }; }
};
ctx.window.document = ctx.document;
vm.createContext(ctx);
for (const rel of [
  'CommentViewer/js/state-settings.js',
  'CommentViewer/js/feed-logger.js',
  'CommentViewer/js/translator-jimaku.js',
  'CommentViewer/js/voicevox-tts.js',
  'CommentViewer/js/feed-renderer.js',
  'CommentViewer/js/twitch-client.js',
  'CommentViewer/js/youtube-poller.js'
]) {
  vm.runInContext(fs.readFileSync(path.join(root, rel), 'utf8'), ctx, { filename: rel });
}
vm.runInContext(`
  userLedgerMap.set('twitch:alice', { platform: 'twitch', user_id: 'alice', call_name: 'ありすちゃん' });
  if (formatSpokenUserNameForComment('twitch', 'alice', 'Alice') !== 'ありすちゃん') {
    throw new Error('registered call_name must not append san');
  }
  if (formatSpokenUserNameForComment('twitch', 'bob', 'Bob') !== 'Bobさん') {
    throw new Error('unregistered user must append san');
  }
  if (replaceAlertUserName('Aliceさんがチャンネルポイントを使いました', 'Alice', 'ありすちゃん') !== 'ありすちゃんがチャンネルポイントを使いました') {
    throw new Error('ttsText alert must replace userName+san with call_name');
  }
`, ctx);
"""
        proc = subprocess.run([node_bin, "-e", script, repo_root], capture_output=True, text=True, check=False, timeout=10)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)


if __name__ == "__main__":
    unittest.main()

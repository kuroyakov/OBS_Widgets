#!/usr/bin/env python3
"""
コメント・アラート履歴ログ (server/feed_log.py) および
GET /api/feed-log/status・POST /api/feed-log・/api/twitch/save-config・
CommentViewer/js/feed-logger.js の単体・統合テスト (Issue #83)

実行:
    python3 -m unittest server/test_feed_log.py
"""

from collections import OrderedDict
from datetime import datetime, timezone
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from server import config as server_config  # noqa: E402
from server import feed_log as server_feed_log  # noqa: E402
from server import handler as server_handler  # noqa: E402


def _http_request(url, method="GET", body=None, headers=None):
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def _reset_feed_log_state(log_dir, restored=True):
    with server_feed_log._lock:
        server_feed_log.LOG_DIR = log_dir
        server_feed_log._session_open = False
        server_feed_log._seen_ids = set()
        server_feed_log._off_stream_seen_ids = OrderedDict()
        server_feed_log._state_restored = restored


def _read_all_feed_entries(log_dir):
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


class _IsolatedFeedLogMixin:
    """LOG_DIR / CONFIG_FILE / キャッシュをテストごとに一時ディレクトリへ隔離する。"""

    def _setup_isolated_env(self):
        self._tmpdir = tempfile.mkdtemp(prefix="obs_widgets_feed_log_")
        self.log_dir = os.path.join(self._tmpdir, "logs")
        self.config_file = os.path.join(self._tmpdir, "twitch_config.json")

        self._orig_log_dir = server_feed_log.LOG_DIR
        self._orig_session_open = server_feed_log._session_open
        self._orig_seen_ids = set(server_feed_log._seen_ids)
        self._orig_off_seen = OrderedDict(server_feed_log._off_stream_seen_ids)
        self._orig_state_restored = server_feed_log._state_restored
        self._orig_off_seen_max = server_feed_log._OFF_STREAM_SEEN_MAX

        self._orig_config_file = server_config.CONFIG_FILE
        self._orig_config_cache = dict(server_config._CONFIG_CACHE)

        server_config.CONFIG_FILE = self.config_file
        server_config._CONFIG_CACHE["key"] = None
        server_config._CONFIG_CACHE["value"] = None
        _reset_feed_log_state(self.log_dir, restored=True)

    def _teardown_isolated_env(self):
        with server_feed_log._lock:
            server_feed_log.LOG_DIR = self._orig_log_dir
            server_feed_log._session_open = self._orig_session_open
            server_feed_log._seen_ids = self._orig_seen_ids
            server_feed_log._off_stream_seen_ids = self._orig_off_seen
            server_feed_log._state_restored = self._orig_state_restored
            server_feed_log._OFF_STREAM_SEEN_MAX = self._orig_off_seen_max

        server_config.CONFIG_FILE = self._orig_config_file
        server_config._CONFIG_CACHE["key"] = self._orig_config_cache["key"]
        server_config._CONFIG_CACHE["value"] = self._orig_config_cache["value"]
        shutil.rmtree(self._tmpdir, ignore_errors=True)

    def _write_config(self, obj):
        with open(self.config_file, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False)
        # mtime_ns の分解能対策として stat を確実に進める
        st = os.stat(self.config_file)
        os.utime(self.config_file, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))


class TestFeedLogUnit(_IsolatedFeedLogMixin, unittest.TestCase):
    def setUp(self):
        self._setup_isolated_env()

    def tearDown(self):
        self._teardown_isolated_env()

    def test_default_disabled_rejects_off_stream_without_side_effects(self):
        # 設定ファイル未存在
        self.assertFalse(server_feed_log.is_off_stream_comments_enabled())
        recorded = server_feed_log.record_events([
            {"kind": "comment", "id": "c1", "user": "alice", "text": "hello"},
        ])
        self.assertEqual(recorded, 0)
        self.assertFalse(os.path.exists(self.log_dir))
        self.assertEqual(len(server_feed_log._off_stream_seen_ids), 0)

        # 設定ファイルあり・feed_log 未指定
        self._write_config({"channel_name": "tester"})
        self.assertFalse(server_feed_log.is_off_stream_comments_enabled())
        recorded = server_feed_log.record_events([
            {"kind": "comment", "id": "c2", "user": "alice", "text": "hello"},
        ])
        self.assertEqual(recorded, 0)
        self.assertFalse(os.path.exists(self.log_dir))
        self.assertEqual(len(server_feed_log._off_stream_seen_ids), 0)

        # 明示的に false
        self._write_config({"feed_log": {"record_off_stream_comments": False}})
        self.assertFalse(server_feed_log.is_off_stream_comments_enabled())
        recorded = server_feed_log.record_events([
            {"kind": "comment", "id": "c3", "user": "alice", "text": "hello"},
        ])
        self.assertEqual(recorded, 0)
        self.assertFalse(os.path.exists(self.log_dir))
        self.assertEqual(len(server_feed_log._off_stream_seen_ids), 0)

    def test_invalid_types_and_load_errors_fallback_to_false(self):
        invalid_configs = [
            {"feed_log": {"record_off_stream_comments": "true"}},
            {"feed_log": {"record_off_stream_comments": "True"}},
            {"feed_log": {"record_off_stream_comments": 1}},
            {"feed_log": {"record_off_stream_comments": 0}},
            {"feed_log": {"record_off_stream_comments": None}},
            {"feed_log": {"record_off_stream_comments": []}},
            {"feed_log": {"record_off_stream_comments": {}}},
            {"feed_log": {}},
            {"feed_log": True},
            {"feed_log": "on"},
            {"feed_log": []},
            {"feed_log": None},
        ]
        for idx, cfg in enumerate(invalid_configs):
            with self.subTest(idx=idx, cfg=cfg):
                self._write_config(cfg)
                self.assertFalse(server_feed_log.is_off_stream_comments_enabled())
                recorded = server_feed_log.record_events([
                    {"kind": "comment", "id": f"bad-{idx}", "text": "nope"},
                ])
                self.assertEqual(recorded, 0)
        self.assertFalse(os.path.exists(self.log_dir))

        # 破損 JSON ファイルでも安全側 False
        with open(self.config_file, "w", encoding="utf-8") as f:
            f.write("{broken json")
        st = os.stat(self.config_file)
        os.utime(self.config_file, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000))
        self.assertFalse(server_feed_log.is_off_stream_comments_enabled())

        # load_twitch_config が例外送出・非 dict を返しても安全側 False
        with mock.patch.object(server_feed_log, "load_twitch_config", side_effect=RuntimeError("boom")):
            self.assertFalse(server_feed_log.is_off_stream_comments_enabled())
        with mock.patch.object(server_feed_log, "load_twitch_config", return_value=["not-a-dict"]):
            self.assertFalse(server_feed_log.is_off_stream_comments_enabled())

    def test_off_stream_enabled_records_only_comments_with_marker(self):
        self._write_config({"feed_log": {"record_off_stream_comments": True}})
        self.assertTrue(server_feed_log.is_off_stream_comments_enabled())

        raw_comment = {
            "kind": "comment",
            "id": "off-1",
            "user": "bob",
            "text": "test off-stream",
            "off_stream": False,  # 入力が False でもサーバー側で True を強制
        }
        recorded = server_feed_log.record_events([
            raw_comment,
            {"kind": "alert", "id": "a-1", "type": "follow", "user": "carol"},
            {"kind": "deletion", "id": "d-1", "targetId": "off-1"},
        ])
        self.assertEqual(recorded, 1)
        # 入力 dict 自体は mutate されないこと
        self.assertIs(raw_comment["off_stream"], False)

        entries = _read_all_feed_entries(self.log_dir)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["kind"], "comment")
        self.assertEqual(entries[0]["id"], "off-1")
        self.assertIs(entries[0]["off_stream"], True)
        self.assertIn("ts", entries[0])

    def test_off_stream_dedup_and_fifo_rotation_isolated_from_session(self):
        self._write_config({"feed_log": {"record_off_stream_comments": True}})
        server_feed_log._OFF_STREAM_SEEN_MAX = 3

        # 同一 id は重複排除
        self.assertEqual(
            server_feed_log.record_events([
                {"kind": "comment", "id": "m1", "text": "1"},
                {"kind": "comment", "id": "m1", "text": "1-dup"},
                {"kind": "comment", "id": "m2", "text": "2"},
                {"kind": "comment", "id": "m3", "text": "3"},
            ]),
            3,
        )
        # 上限 3 を超える m4 を入れると最古の m1 が押し出される
        self.assertEqual(
            server_feed_log.record_events([
                {"kind": "comment", "id": "m4", "text": "4"},
            ]),
            1,
        )
        self.assertEqual(list(server_feed_log._off_stream_seen_ids.keys()), ["m2", "m3", "m4"])

        # m2 はまだ重複扱い、m1 はローテーション済みなので再記録可能
        self.assertEqual(
            server_feed_log.record_events([
                {"kind": "comment", "id": "m2", "text": "2-dup"},
                {"kind": "comment", "id": "m1", "text": "1-again"},
            ]),
            1,
        )
        self.assertEqual(list(server_feed_log._off_stream_seen_ids.keys()), ["m3", "m4", "m1"])

        # 配信セッションの開始・終了で _seen_ids がクリアされても _off_stream_seen_ids とは分離される
        self.assertEqual(
            server_feed_log.record_events([
                {"kind": "stream", "event": "start"},
                {"kind": "comment", "id": "m3", "text": "during-stream-ok"},
                {"kind": "stream", "event": "end"},
            ]),
            3,
        )
        self.assertEqual(len(server_feed_log._seen_ids), 0)
        self.assertEqual(list(server_feed_log._off_stream_seen_ids.keys()), ["m3", "m4", "m1"])

    def test_in_stream_behavior_unchanged_and_strips_off_stream_key(self):
        # 配信外設定が True でも、配信中は従来どおり off_stream を付けず、混入も除去する
        self._write_config({"feed_log": {"record_off_stream_comments": True}})

        in_comment = {
            "kind": "comment",
            "id": "live-1",
            "user": "alice",
            "text": "hello live",
            "off_stream": True,
        }
        recorded = server_feed_log.record_events([
            {"kind": "stream", "event": "start", "title": "Live"},
            in_comment,
            {"kind": "comment", "id": "live-1", "user": "alice", "text": "dup"},
            {"kind": "alert", "id": "alert-1", "type": "sub", "off_stream": True},
            {"kind": "deletion", "id": "del-1", "targetId": "live-1", "off_stream": True},
            {"kind": "stream", "event": "end"},
        ])
        self.assertEqual(recorded, 5)
        # 入力 dict は mutate されないこと
        self.assertIs(in_comment["off_stream"], True)

        entries = _read_all_feed_entries(self.log_dir)
        self.assertEqual([e["kind"] for e in entries], ["stream", "comment", "alert", "deletion", "stream"])
        for e in entries[1:4]:
            self.assertNotIn("off_stream", e)

    def test_restore_state_does_not_open_session_with_trailing_off_stream_comments(self):
        os.makedirs(self.log_dir, exist_ok=True)
        now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        log_path = os.path.join(self.log_dir, datetime.now().strftime("feed-%Y%m%d.jsonl"))

        # ケース1: stream マーカーなし、off_stream コメントのみ
        with open(log_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({"kind": "comment", "id": "o1", "text": "hi", "off_stream": True, "ts": now_iso}) + "\n")

        _reset_feed_log_state(self.log_dir, restored=False)
        self.assertFalse(server_feed_log.session_open())

        # ケース2: start -> end の後に off_stream コメントが複数行ある
        with open(log_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({"kind": "stream", "event": "start", "ts": now_iso}) + "\n")
            f.write(json.dumps({"kind": "comment", "id": "c1", "text": "live", "ts": now_iso}) + "\n")
            f.write(json.dumps({"kind": "stream", "event": "end", "ts": now_iso}) + "\n")
            f.write(json.dumps({"kind": "comment", "id": "o2", "text": "after", "off_stream": True, "ts": now_iso}) + "\n")

        _reset_feed_log_state(self.log_dir, restored=False)
        self.assertFalse(server_feed_log.session_open())


class TestFeedLogHttpApi(_IsolatedFeedLogMixin, unittest.TestCase):
    def setUp(self):
        self._setup_isolated_env()
        self._write_config({"channel_name": "tester", "api_token": "test-api-token-123"})

        class _SilentHandler(server_handler.UnifiedWidgetHandler):
            def log_message(self, format, *args):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _SilentHandler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=3)
        self._teardown_isolated_env()

    def _url(self, path):
        return f"http://127.0.0.1:{self.port}{path}"

    def _auth_headers(self):
        return {
            "Content-Type": "application/json",
            "X-OBS-Widgets-Token": "test-api-token-123",
            "Origin": f"http://127.0.0.1:{self.port}",
        }

    def test_status_and_post_feed_log_reflect_config_without_restart(self):
        # 初期状態: session_open=False, record_off_stream_comments=False
        status, body = _http_request(self._url("/api/feed-log/status"))
        self.assertEqual(status, 200)
        self.assertEqual(
            json.loads(body.decode("utf-8")),
            {"session_open": False, "record_off_stream_comments": False},
        )

        # OFF 時に配信外コメントを POST しても記録されない（ファイル未作成）
        status, body = _http_request(
            self._url("/api/feed-log"),
            method="POST",
            body=json.dumps({"kind": "comment", "id": "http-1", "text": "off"}).encode("utf-8"),
            headers=self._auth_headers(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body.decode("utf-8")), {"recorded": 0})
        self.assertFalse(os.path.exists(self.log_dir))

        # サーバー再起動なしで twitch_config.json を編集して ON にする
        self._write_config({
            "channel_name": "tester",
            "api_token": "test-api-token-123",
            "feed_log": {"record_off_stream_comments": True},
        })

        status, body = _http_request(self._url("/api/feed-log/status"))
        self.assertEqual(status, 200)
        self.assertEqual(
            json.loads(body.decode("utf-8")),
            {"session_open": False, "record_off_stream_comments": True},
        )

        # ON 時に配信外コメントを POST すると off_stream: true 付きで記録される
        status, body = _http_request(
            self._url("/api/feed-log"),
            method="POST",
            body=json.dumps({"kind": "comment", "id": "http-2", "text": "on"}).encode("utf-8"),
            headers=self._auth_headers(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body.decode("utf-8")), {"recorded": 1})

        entries = _read_all_feed_entries(self.log_dir)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["id"], "http-2")
        self.assertIs(entries[0]["off_stream"], True)

    def test_save_config_rejects_feed_log_key_without_side_effects(self):
        self.assertNotIn("feed_log", server_config.CLIENT_WRITABLE_CONFIG_KEYS)

        with open(self.config_file, "r", encoding="utf-8") as f:
            before_raw = f.read()
        status, body = _http_request(
            self._url("/api/twitch/save-config"),
            method="POST",
            body=json.dumps({"feed_log": {"record_off_stream_comments": True}}).encode("utf-8"),
            headers=self._auth_headers(),
        )
        self.assertEqual(status, 400)
        err = json.loads(body.decode("utf-8"))
        self.assertIn("feed_log", err.get("error", ""))

        # 設定ファイルに書き込まれていないこと（副作用なし）
        with open(self.config_file, "r", encoding="utf-8") as f:
            after_raw = f.read()
        self.assertEqual(before_raw, after_raw)
        self.assertFalse(server_feed_log.is_off_stream_comments_enabled())


class TestFeedLoggerJs(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "node is required for JS behavior test")
    def test_feed_logger_js_sends_comments_off_stream_and_gates_alerts_deletions(self):
        js_path = os.path.join(REPO_ROOT, "CommentViewer", "js", "feed-logger.js")
        driver = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const code = fs.readFileSync(process.argv[1], 'utf8');
const calls = [];
let rejectNextPost = false;

const sandbox = {
  API_BASE: 'http://localhost:8080',
  window: {},
  setTimeout: () => 0,
  authFetch(url, opts) {
    if (url.endsWith('/api/feed-log/status')) {
      return Promise.resolve({
        ok: true,
        json: () => Promise.resolve({ session_open: false, record_off_stream_comments: false })
      });
    }
    calls.push({ url, method: opts && opts.method, body: JSON.parse(opts.body) });
    if (rejectNextPost) {
      rejectNextPost = false;
      return Promise.reject(new Error('network error'));
    }
    return Promise.resolve({ ok: true, json: () => Promise.resolve({ recorded: 1 }) });
  }
};

vm.runInNewContext(code, sandbox);
const FeedLog = sandbox.window.FeedLog;

// 配信外: comment は送信され、alert / deletion は送信されない
FeedLog.record({ kind: 'comment', id: 'c1', text: 'off-stream' });
FeedLog.record({ kind: 'alert', id: 'a1', type: 'follow' });
FeedLog.record({ kind: 'deletion', id: 'd1', targetId: 'c1' });
assert.strictEqual(calls.length, 1);
assert.strictEqual(calls[0].body.kind, 'comment');
assert.strictEqual(calls[0].body.id, 'c1');

// 送信失敗時も例外を投げない (fire-and-forget)
rejectNextPost = true;
assert.doesNotThrow(() => {
  FeedLog.record({ kind: 'comment', id: 'c-err', text: 'fail-safe' });
});
assert.strictEqual(calls.length, 2);

// 配信中: stream start / comment / alert / deletion がすべて送信される
FeedLog.streamStarted({ title: 'Live' });
FeedLog.record({ kind: 'comment', id: 'c2', text: 'in-stream' });
FeedLog.record({ kind: 'alert', id: 'a2', type: 'sub' });
FeedLog.record({ kind: 'deletion', id: 'd2', targetId: 'c2' });
assert.strictEqual(calls.length, 6);
assert.deepStrictEqual(
  calls.slice(2).map(c => c.body.kind),
  ['stream', 'comment', 'alert', 'deletion']
);

// 配信終了後: 再び comment のみ送信、alert / deletion は抑止
FeedLog.streamEnded();
FeedLog.record({ kind: 'comment', id: 'c3', text: 'after-end' });
FeedLog.record({ kind: 'alert', id: 'a3', type: 'follow' });
FeedLog.record({ kind: 'deletion', id: 'd3', targetId: 'c3' });
assert.strictEqual(calls.length, 8);
assert.deepStrictEqual(
  calls.slice(6).map(c => c.body.kind),
  ['stream', 'comment']
);

// Promise rejection が unhandledRejection にならないことを確認して終了
setImmediate(() => {
  console.log('OK');
});
"""
        res = subprocess.run(
            ["node", "-e", driver, js_path],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(res.returncode, 0, f"stdout={res.stdout}\nstderr={res.stderr}")
        self.assertIn("OK", res.stdout)


if __name__ == "__main__":
    unittest.main()

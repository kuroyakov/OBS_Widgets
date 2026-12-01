#!/usr/bin/env python3
"""
TTS 読み上げ状態管理 (server/tts_state.py) および
GET /api/tts/status・POST /api/tts/state・voicevox-tts.js のテスト (Issue #81)

実行:
    python3 -m unittest server/test_tts_state.py
"""

import http.client
import json
import os
import shutil
import subprocess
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
from server import tts_state as server_tts_state  # noqa: E402


def _http_request(url, method="GET", body=None, headers=None):
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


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


class _FakeClock:
    def __init__(self, initial=1000.0):
        self.now = float(initial)

    def __call__(self):
        return self.now

    def advance(self, delta):
        self.now += float(delta)


class TestTtsStateStoreUnit(unittest.TestCase):
    def test_initial_status_and_single_client_lifecycle(self):
        clock = _FakeClock(1000.0)
        store = server_tts_state.TtsStateStore(time_fn=clock)

        init = store.get_status()
        self.assertEqual(
            init,
            {
                "speaking": False,
                "active_clients": 0,
                "total_queue_len": 0,
                "seq": 0,
                "updated_at": 0.0,
                "ttl_sec": server_tts_state.DEFAULT_TTS_STATE_TTL_SEC,
            },
        )

        st1 = store.update("  cv_1-a  ", True, queue_len=2, seq=1)
        self.assertEqual(
            st1,
            {
                "speaking": True,
                "active_clients": 1,
                "total_queue_len": 2,
                "seq": 1,
                "updated_at": 1000.0,
                "ttl_sec": server_tts_state.DEFAULT_TTS_STATE_TTL_SEC,
            },
        )

        clock.advance(3.0)
        st2 = store.update("cv_1-a", False, queue_len=0, seq=2)
        self.assertEqual(
            st2,
            {
                "speaking": False,
                "active_clients": 0,
                "total_queue_len": 0,
                "seq": 2,
                "updated_at": 1003.0,
                "ttl_sec": server_tts_state.DEFAULT_TTS_STATE_TTL_SEC,
            },
        )

    def test_multi_client_aggregation(self):
        clock = _FakeClock(2000.0)
        store = server_tts_state.TtsStateStore(time_fn=clock)

        store.update("client_a", True, queue_len=3, seq=1)
        clock.advance(1.0)
        st = store.update("client_b", True, queue_len=2, seq=1)
        self.assertTrue(st["speaking"])
        self.assertEqual(st["active_clients"], 2)
        self.assertEqual(st["total_queue_len"], 5)

        clock.advance(1.0)
        st = store.update("client_a", False, queue_len=0, seq=2)
        self.assertTrue(st["speaking"])
        self.assertEqual(st["active_clients"], 1)
        self.assertEqual(st["total_queue_len"], 2)

        clock.advance(1.0)
        st = store.update("client_b", False, queue_len=0, seq=2)
        self.assertFalse(st["speaking"])
        self.assertEqual(st["active_clients"], 0)
        self.assertEqual(st["total_queue_len"], 0)

    def test_stale_seq_is_ignored_without_side_effects(self):
        clock = _FakeClock(3000.0)
        store = server_tts_state.TtsStateStore(time_fn=clock)

        s1 = store.update("client_a", True, queue_len=1, seq=5)
        clock.advance(2.0)

        # seq == existing.seq (5) -> 無視 (副作用なし)
        s_eq = store.update("client_a", False, queue_len=0, seq=5)
        self.assertEqual(s_eq, s1)

        # seq < existing.seq (4) -> 無視 (副作用なし)
        s_lt = store.update("client_a", False, queue_len=0, seq=4)
        self.assertEqual(s_lt, s1)

        # seq == 0 は順序比較の対象外なので受理される
        s_zero = store.update("client_a", False, queue_len=0, seq=0)
        self.assertFalse(s_zero["speaking"])
        self.assertEqual(s_zero["seq"], s1["seq"] + 1)

    def test_ttl_auto_expiration_and_stale_packet_after_expiry(self):
        clock = _FakeClock(4000.0)
        store = server_tts_state.TtsStateStore(time_fn=clock)

        store.update("client_a", True, queue_len=2, seq=10)
        clock.advance(server_tts_state.DEFAULT_TTS_STATE_TTL_SEC - 0.1)
        still_active = store.get_status()
        self.assertTrue(still_active["speaking"])
        self.assertEqual(still_active["active_clients"], 1)
        self.assertEqual(still_active["total_queue_len"], 2)

        # TTL 超過で自動失効
        clock.advance(0.2)
        expired = store.get_status()
        self.assertFalse(expired["speaking"])
        self.assertEqual(expired["active_clients"], 0)
        self.assertEqual(expired["total_queue_len"], 0)
        self.assertEqual(expired["seq"], 2)

        # 失効前の遅延パケット (seq <= 10) は無視される
        clock.advance(1.0)
        after_stale = store.update("client_a", True, queue_len=1, seq=9)
        self.assertEqual(after_stale, expired)

        # 新しい seq (11) は受理される
        reactivated = store.update("client_a", True, queue_len=1, seq=11)
        self.assertTrue(reactivated["speaking"])
        self.assertEqual(reactivated["active_clients"], 1)

    def test_max_tracked_clients_cap_evicts_idle_first(self):
        clock = _FakeClock(5000.0)
        store = server_tts_state.TtsStateStore(max_clients=3, time_fn=clock)

        store.update("active_1", True, queue_len=1, seq=1)
        clock.advance(1.0)
        store.update("idle_1", False, queue_len=0, seq=1)
        clock.advance(1.0)
        store.update("active_2", True, queue_len=2, seq=1)
        self.assertEqual(store.tracked_client_count(), 3)

        # 4 台目を追加すると idle_1 が優先的に追い出され、active 2 台は残る
        clock.advance(1.0)
        st = store.update("active_3", True, queue_len=1, seq=1)
        self.assertEqual(store.tracked_client_count(), 3)
        self.assertEqual(st["active_clients"], 3)
        self.assertEqual(st["total_queue_len"], 4)

    def test_validation_rejects_invalid_inputs_without_side_effects(self):
        clock = _FakeClock(6000.0)
        store = server_tts_state.TtsStateStore(time_fn=clock)
        baseline = store.update("valid_client", True, queue_len=1, seq=1)

        invalid_calls = [
            {"client_id": "", "speaking": False},
            {"client_id": "   ", "speaking": False},
            {"client_id": "a" * 65, "speaking": False},
            {"client_id": "bad/id", "speaking": False},
            {"client_id": "bad id", "speaking": False},
            {"client_id": 123, "speaking": False},
            {"client_id": None, "speaking": False},
            {"client_id": "valid_client", "speaking": 1},
            {"client_id": "valid_client", "speaking": "true"},
            {"client_id": "valid_client", "speaking": None},
            {"client_id": "valid_client", "speaking": False, "queue_len": -1},
            {"client_id": "valid_client", "speaking": False, "queue_len": True},
            {"client_id": "valid_client", "speaking": False, "queue_len": 1.5},
            {"client_id": "valid_client", "speaking": False, "queue_len": "1"},
            {"client_id": "valid_client", "speaking": False, "queue_len": None},
            {"client_id": "valid_client", "speaking": False, "seq": -1},
            {"client_id": "valid_client", "speaking": False, "seq": False},
            {"client_id": "valid_client", "speaking": False, "seq": 1.2},
            {"client_id": "valid_client", "speaking": False, "seq": "2"},
            {"client_id": "valid_client", "speaking": False, "seq": None},
        ]
        for kwargs in invalid_calls:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    store.update(**kwargs)
                self.assertEqual(store.get_status(), baseline)

    def test_thread_safety_concurrent_updates(self):
        store = server_tts_state.TtsStateStore()
        errors = []

        def worker(idx):
            try:
                cid = f"worker_{idx}"
                for step in range(1, 31):
                    store.update(cid, (step % 2) == 1, queue_len=step % 3, seq=step)
                    store.get_status()
                store.update(cid, False, queue_len=0, seq=31)
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)

        self.assertEqual(errors, [])
        final = store.get_status()
        self.assertFalse(final["speaking"])
        self.assertEqual(final["active_clients"], 0)
        self.assertEqual(final["total_queue_len"], 0)

    def test_non_finite_ttl_sec_rejected(self):
        for bad_ttl in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(ttl_sec=bad_ttl):
                with self.assertRaises(ValueError):
                    server_tts_state.TtsStateStore(ttl_sec=bad_ttl)
        self.assertEqual(server_tts_state.TtsStateStore(ttl_sec=10)._ttl_sec, 10.0)
        self.assertEqual(server_tts_state.TtsStateStore(ttl_sec=2.5)._ttl_sec, 2.5)

    def test_seq_zero_preserves_existing_watermark(self):
        store = server_tts_state.TtsStateStore()
        s1 = store.update("c1", True, queue_len=2, seq=5)
        self.assertEqual(s1["seq"], 1)
        # seq=0 の更新で speaking/queue_len は更新されても seq ウォーターマーク (5) は保全される
        s2 = store.update("c1", False, queue_len=0, seq=0)
        self.assertEqual(s2["seq"], 2)
        self.assertFalse(s2["speaking"])
        # 遅延した過去パケット (seq=3 <= 5) は拒否される
        s3 = store.update("c1", True, queue_len=4, seq=3)
        self.assertEqual(s3["seq"], 2)
        self.assertFalse(s3["speaking"])

    def test_import_does_not_spawn_background_threads(self):
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        code = (
            "import threading, server.tts_state; "
            "names = [t.name for t in threading.enumerate()]; "
            "assert len(names) == 1 and names[0] == 'MainThread', names"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=repo_root,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"stderr: {proc.stderr}")
        self.assertEqual(proc.stderr, "")


class TestTtsStateHttpApi(unittest.TestCase):
    def setUp(self):
        server_tts_state.reset_tts_state()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), server_handler.UnifiedWidgetHandler)
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        server_tts_state.reset_tts_state()

    def test_get_and_post_tts_state_roundtrip_and_aggregation(self):
        status, body = _http_request(f"{self.base_url}/api/tts/status")
        self.assertEqual(status, 200)
        data = json.loads(body.decode("utf-8"))
        self.assertFalse(data["speaking"])
        self.assertEqual(data["active_clients"], 0)
        self.assertEqual(data["total_queue_len"], 0)
        self.assertEqual(data["ttl_sec"], server_tts_state.DEFAULT_TTS_STATE_TTL_SEC)

        # Client 1 speaking
        status, body = _http_request(
            f"{self.base_url}/api/tts/state",
            method="POST",
            body=json.dumps({"client_id": "cv-1", "speaking": True, "queue_len": 2, "seq": 1}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 200)
        d1 = json.loads(body.decode("utf-8"))
        self.assertTrue(d1["speaking"])
        self.assertEqual(d1["active_clients"], 1)
        self.assertEqual(d1["total_queue_len"], 2)

        # Client 2 speaking
        status, body = _http_request(
            f"{self.base_url}/api/tts/state",
            method="POST",
            body=json.dumps({"client_id": "cv-2", "speaking": True, "queue_len": 1, "seq": 1}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 200)
        d2 = json.loads(body.decode("utf-8"))
        self.assertTrue(d2["speaking"])
        self.assertEqual(d2["active_clients"], 2)
        self.assertEqual(d2["total_queue_len"], 3)

        # Client 1 stale seq -> ignored
        status, body = _http_request(
            f"{self.base_url}/api/tts/state",
            method="POST",
            body=json.dumps({"client_id": "cv-1", "speaking": False, "queue_len": 0, "seq": 1}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body.decode("utf-8")), d2)

        # Both idle
        _http_request(
            f"{self.base_url}/api/tts/state",
            method="POST",
            body=json.dumps({"client_id": "cv-1", "speaking": False, "queue_len": 0, "seq": 2}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        status, body = _http_request(
            f"{self.base_url}/api/tts/state",
            method="POST",
            body=json.dumps({"client_id": "cv-2", "speaking": False, "queue_len": 0, "seq": 2}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 200)
        d_idle = json.loads(body.decode("utf-8"))
        self.assertFalse(d_idle["speaking"])
        self.assertEqual(d_idle["active_clients"], 0)
        self.assertEqual(d_idle["total_queue_len"], 0)

    def test_post_rejects_invalid_payloads_with_400_and_no_side_effects(self):
        # Seed known state
        _http_request(
            f"{self.base_url}/api/tts/state",
            method="POST",
            body=json.dumps({"client_id": "cv-seed", "speaking": True, "queue_len": 1, "seq": 1}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        before = server_tts_state.get_tts_status()

        bad_payloads = [
            {},
            {"client_id": "cv-seed"},
            {"speaking": False},
            {"client_id": "", "speaking": False},
            {"client_id": "bad/id", "speaking": False},
            {"client_id": "cv-seed", "speaking": "false"},
            {"client_id": "cv-seed", "speaking": 0},
            {"client_id": "cv-seed", "speaking": False, "queue_len": True},
            {"client_id": "cv-seed", "speaking": False, "queue_len": -1},
            {"client_id": "cv-seed", "speaking": False, "seq": False},
            {"client_id": "cv-seed", "speaking": False, "seq": -2},
        ]
        for payload in bad_payloads:
            with self.subTest(payload=payload):
                status, body = _http_request(
                    f"{self.base_url}/api/tts/state",
                    method="POST",
                    body=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
                self.assertEqual(status, 400)
                self.assertIn("error", json.loads(body.decode("utf-8")))
                self.assertEqual(server_tts_state.get_tts_status(), before)

    def test_post_requires_local_or_token_and_rejects_null_origin(self):
        before = server_tts_state.get_tts_status()

        # Origin: null -> 403, no side effect
        status, hdrs, _ = _raw_http_request(
            self.port,
            "POST",
            "/api/tts/state",
            body=json.dumps({"client_id": "cv-null", "speaking": True, "seq": 1}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Origin": "null"},
        )
        self.assertEqual(status, 403)
        self.assertNotIn("access-control-allow-origin", hdrs)
        self.assertEqual(server_tts_state.get_tts_status(), before)

        # Non-local without token -> 401, no side effect
        with mock.patch.object(
            server_handler.UnifiedWidgetHandler,
            "_client_is_local",
            return_value=False,
        ):
            status_401, body_401 = _http_request(
                f"{self.base_url}/api/tts/state",
                method="POST",
                body=json.dumps({"client_id": "cv-lan", "speaking": True, "seq": 1}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(status_401, 401)
            self.assertIn("error", json.loads(body_401.decode("utf-8")))
            self.assertEqual(server_tts_state.get_tts_status(), before)

            # Non-local with valid token -> 200
            token = server_handler.get_or_create_api_token()
            status_200, body_200 = _http_request(
                f"{self.base_url}/api/tts/state",
                method="POST",
                body=json.dumps({"client_id": "cv-lan", "speaking": True, "seq": 1}).encode("utf-8"),
                headers={"Content-Type": "application/json", "X-Widget-Token": token},
            )
            self.assertEqual(status_200, 200)
            self.assertTrue(json.loads(body_200.decode("utf-8"))["speaking"])

    def test_returns_404_when_disabled(self):
        with mock.patch.object(server_handler, "_TTS_STATE_ENABLED", False):
            status_get, _ = _http_request(f"{self.base_url}/api/tts/status")
            self.assertEqual(status_get, 404)
            status_post, _ = _http_request(
                f"{self.base_url}/api/tts/state",
                method="POST",
                body=json.dumps({"client_id": "cv-1", "speaking": True}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(status_post, 404)

    def test_log_message_suppresses_get_tts_status_200(self):
        dummy = object.__new__(server_handler.UnifiedWidgetHandler)
        with mock.patch("http.server.SimpleHTTPRequestHandler.log_message") as mock_super:
            dummy.log_message('"%s" %s %s', "GET /api/tts/status HTTP/1.1", "200", "-")
            mock_super.assert_not_called()

            dummy.log_message('"%s" %s %s', "GET /api/tts/status HTTP/1.1", "500", "-")
            mock_super.assert_called_once()


class TestVoicevoxTtsJsBehavior(unittest.TestCase):
    def test_voicevox_tts_js_lifecycle_heartbeat_and_unload(self):
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node is not installed in PATH")

        js_path = os.path.join(REPO_ROOT, "CommentViewer", "js", "voicevox-tts.js")
        script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const code = fs.readFileSync(process.argv[1], 'utf8');

function createHarness({ voicevoxOk = true, authFetchShouldFail = false } = {}) {
  const posts = [];
  const intervals = new Map();
  let nextIntervalId = 1;
  const listeners = {};
  const audioInstances = [];

  const sandbox = {
    console: { warn() {}, log() {}, error() {} },
    API_BASE: 'http://localhost:8080',
    VOICEVOX_DIRECT_URL: 'http://127.0.0.1:50021',
    settings: { tts_enabled: true, speaker_id: 3, tts_speed: 1.05, tts_volume: 1.0 },
    dotVoicevox: { className: 'dot warn', title: '', classList: { contains: () => true } },
    selSpeaker: { value: '3', innerHTML: '', options: [], appendChild() {} },
    btnReloadSpeakers: { addEventListener() {} },
    document: { createElement: () => ({ value: '', textContent: '' }) },
    replaceRemainingEnglishWithJapanese: (s) => s,
    URL: {
      createObjectURL: () => 'blob:mock-audio',
      revokeObjectURL: () => {},
    },
    crypto: { randomUUID: () => '12345678-1234-4321-abcd-1234567890ab' },
    window: {
      addEventListener(type, fn) {
        listeners[type] = listeners[type] || [];
        listeners[type].push(fn);
      },
    },
    setInterval(fn, ms) {
      const id = nextIntervalId++;
      intervals.set(id, { fn, ms });
      return id;
    },
    clearInterval(id) {
      intervals.delete(id);
    },
    Audio: class MockAudio {
      constructor(url) {
        this.url = url;
        this.onended = null;
        this.onerror = null;
        audioInstances.push(this);
      }
      play() {
        return Promise.resolve();
      }
      pause() {}
      removeAttribute() {}
      load() {}
    },
    fetch: async (url) => {
      if (url.startsWith('http://127.0.0.1:50021/audio_query')) {
        if (!voicevoxOk) throw new Error('ECONNREFUSED');
        return { ok: true, json: async () => ({}) };
      }
      if (url.startsWith('http://127.0.0.1:50021/synthesis')) {
        if (!voicevoxOk) throw new Error('ECONNREFUSED');
        return { ok: true, blob: async () => ({ size: 10 }) };
      }
      throw new Error('unexpected fetch: ' + url);
    },
    authFetch: (url, opts) => {
      if (url.endsWith('/api/tts/state')) {
        posts.push({ url, opts, body: JSON.parse(opts.body) });
        if (authFetchShouldFail) {
          return Promise.reject(new Error('network error'));
        }
        return Promise.resolve({ ok: true, json: async () => ({}) });
      }
      if (url.endsWith('/api/voicevox/tts')) {
        if (!voicevoxOk) return Promise.resolve({ ok: false, status: 503 });
        return Promise.resolve({ ok: true, blob: async () => ({ size: 10 }) });
      }
      return Promise.resolve({ ok: false, status: 404 });
    },
  };

  vm.createContext(sandbox);
  vm.runInContext(code, sandbox);

  const flushMicrotasks = async () => {
    for (let i = 0; i < 5; i++) {
      await new Promise((resolve) => setImmediate(resolve));
    }
  };

  return { sandbox, posts, intervals, listeners, audioInstances, flushMicrotasks };
}

(async () => {
  // 1. tts_enabled=false / empty text -> never notifies speaking:true
  {
    const h = createHarness();
    h.sandbox.settings.tts_enabled = false;
    h.sandbox.enqueueTts('こんにちは');
    await h.flushMicrotasks();
    assert.strictEqual(h.posts.length, 0);

    h.sandbox.settings.tts_enabled = true;
    h.sandbox.enqueueTts('   ');
    await h.flushMicrotasks();
    assert.strictEqual(h.posts.length, 0);
  }

  // 2. Consecutive queued utterances + heartbeat + idle transition
  {
    const h = createHarness();
    h.sandbox.enqueueTts('ひとつめ');
    await h.flushMicrotasks();
    assert.strictEqual(h.audioInstances.length, 1);
    assert.strictEqual(h.posts.length, 1);
    assert.strictEqual(h.posts[0].body.speaking, true);
    assert.strictEqual(h.posts[0].body.queue_len, 1);
    assert.strictEqual(h.posts[0].body.seq, 1);

    // Enqueue second while first is playing
    h.sandbox.enqueueTts('ふたつめ');
    await h.flushMicrotasks();
    assert.strictEqual(h.posts.length, 2);
    assert.strictEqual(h.posts[1].body.speaking, true);
    assert.strictEqual(h.posts[1].body.queue_len, 1);
    assert.strictEqual(h.posts[1].body.seq, 2);

    // Heartbeat timer (5000ms) is active
    const hbEntries = Array.from(h.intervals.values()).filter((e) => e.ms === 5000);
    assert.strictEqual(hbEntries.length, 1);
    hbEntries[0].fn();
    assert.strictEqual(h.posts.length, 3);
    assert.strictEqual(h.posts[2].body.speaking, true);
    assert.strictEqual(h.posts[2].body.seq, 3);

    // Finish first audio -> must NOT send speaking:false yet because queue has second
    h.audioInstances[0].onended();
    await h.flushMicrotasks();
    assert.strictEqual(h.audioInstances.length, 2);
    assert.ok(h.posts.every((p) => p.body.speaking === true));

    // Finish second audio -> now queue is empty -> sends speaking:false and stops heartbeat
    h.audioInstances[1].onended();
    await h.flushMicrotasks();
    const last = h.posts[h.posts.length - 1];
    assert.strictEqual(last.body.speaking, false);
    assert.strictEqual(last.body.queue_len, 0);
    assert.strictEqual(
      Array.from(h.intervals.values()).filter((e) => e.ms === 5000).length,
      0
    );
  }

  // 3. VOICEVOX not running -> speaking:true does NOT linger
  {
    const h = createHarness({ voicevoxOk: false });
    h.sandbox.enqueueTts('テスト');
    await h.flushMicrotasks();
    assert.strictEqual(h.posts.length, 2);
    assert.strictEqual(h.posts[0].body.speaking, true);
    assert.strictEqual(h.posts[1].body.speaking, false);
    assert.strictEqual(
      Array.from(h.intervals.values()).filter((e) => e.ms === 5000).length,
      0
    );
  }

  // 4. authFetch failure does NOT break playback
  {
    const h = createHarness({ voicevoxOk: true, authFetchShouldFail: true });
    h.sandbox.enqueueTts('通知失敗しても再生');
    await h.flushMicrotasks();
    assert.strictEqual(h.audioInstances.length, 1);
    h.audioInstances[0].onended();
    await h.flushMicrotasks();
    assert.strictEqual(h.posts[h.posts.length - 1].body.speaking, false);
  }

  // 5. pagehide sends speaking:false with keepalive:true only when speaking
  {
    const h = createHarness();
    // Idle pagehide -> no POST
    for (const fn of (h.listeners.pagehide || [])) fn();
    assert.strictEqual(h.posts.length, 0);

    // Speaking pagehide -> POST with keepalive:true and speaking:false via fetch
    const keepalivePosts = [];
    h.sandbox.fetch = (url, opts) => {
      keepalivePosts.push({ url, opts, body: JSON.parse(opts.body) });
      return Promise.resolve({ ok: true });
    };
    h.sandbox.enqueueTts('離脱テスト');
    await h.flushMicrotasks();
    assert.strictEqual(h.posts.length, 1);
    for (const fn of (h.listeners.pagehide || [])) fn();
    assert.strictEqual(keepalivePosts.length, 1);
    assert.strictEqual(keepalivePosts[0].body.speaking, false);
    assert.strictEqual(keepalivePosts[0].opts.keepalive, true);
  }

  // 6. pagehide dispatches fetch synchronously even when authFetch is pending
  {
    const h = createHarness();
    h.sandbox.enqueueTts('トークン未解決離脱テスト');
    await h.flushMicrotasks();
    assert.strictEqual(h.posts.length, 1);

    const syncFetchCalls = [];
    h.sandbox.authFetch = () => new Promise(() => {});
    h.sandbox.getCachedWidgetApiToken = () => 'cached-tok-123';
    h.sandbox.fetch = (url, opts) => {
      syncFetchCalls.push({ url, opts, body: JSON.parse(opts.body) });
      return Promise.resolve({ ok: true });
    };

    for (const fn of (h.listeners.pagehide || [])) fn();
    assert.strictEqual(syncFetchCalls.length, 1);
    assert.strictEqual(syncFetchCalls[0].body.speaking, false);
    assert.strictEqual(syncFetchCalls[0].opts.keepalive, true);
    assert.strictEqual(syncFetchCalls[0].opts.headers['X-Widget-Token'], 'cached-tok-123');
  }
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
        proc = subprocess.run(
            [node_bin, "-e", script, js_path],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"voicevox-tts.js test failed:\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
